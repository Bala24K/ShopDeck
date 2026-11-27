"""
Search orchestration: StructuredQuery -> retailers -> listings, progressively.

    select retailers   live + category/region/merchant compatible; the rest
                       are reported (awaiting credentials, blocked, disabled)
    per retailer       cache lookup per page: fresh -> serve; stale -> serve
                       labelled stale and queue a background revalidation;
                       miss -> live search under the retailer deadline
    live page          connector.search -> (optional) detail fetch for the
                       top listings lacking specs -> extraction -> persist
                       (one transaction per page) -> cache -> emit
    fan-out            one thread per retailer, all under one overall
                       deadline; a slow or failing retailer never blocks the
                       others, and its outcome says why
    cancellation       `cancel` (threading.Event) is checked between pages
                       and before detail fetches; HTTP calls carry the
                       deadline, so threads finish promptly

Events (dicts) go to `on_event` as they happen:
    {"type": "retailer", "retailer": key, "status": "searching"}
    {"type": "results", "retailer": key, "cache": "live|fresh|stale", "listing_ids": [...]}
    {"type": "retailer", "retailer": key, "status": ok|empty|failed|timeout|skipped|..., "detail": ...}
    {"type": "done", "summary": {...}}
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from typing import Callable
from uuid import UUID

from sqlalchemy import select

from app.config import get_settings
from app.database.session import SessionLocal
from app.discovery import cache
from app.discovery.categories import get_registry
from app.discovery.connectors import registry as connector_registry
from app.discovery.connectors.base import (
    ConnectorError, ConnectorErrorKind, ConnectorStatus, RawListing, RetailerConfig, SearchRequest,
)
from app.discovery.persistence import Extracted, upsert_listings, utcnow
from app.discovery.query.schema import StructuredQuery
from app.models.discovery import Retailer
from app.parsers.http import BlockedDestination, DeadlineExceeded

log = logging.getLogger("shopdeck.discovery.search")


@dataclass
class RetailerOutcome:
    key: str
    name: str
    status: str = "pending"          # ok | empty | failed | timeout | cancelled | skipped | awaiting_credentials | blocked_by_policy | disabled
    detail: str = ""
    cache: str | None = None         # live | fresh | stale | mixed
    listing_ids: list[UUID] = field(default_factory=list)
    pages: int = 0
    latency_ms: float | None = None
    first_result_ms: float | None = None
    issues: list[dict] = field(default_factory=list)
    revalidation_queued: bool = False

    def to_dict(self) -> dict:
        return {"key": self.key, "name": self.name, "status": self.status, "detail": self.detail, "cache": self.cache,
                "results": len(self.listing_ids), "pages": self.pages, "latency_ms": self.latency_ms,
                "first_result_ms": self.first_result_ms, "issues": self.issues[:10], "revalidation_queued": self.revalidation_queued}


@dataclass
class SearchRun:
    query: StructuredQuery
    outcomes: dict[str, RetailerOutcome]
    listing_ids: list[UUID]
    elapsed_ms: float
    first_result_ms: float | None

    def summary(self) -> dict:
        return {"retailers": [o.to_dict() for o in self.outcomes.values()], "results": len(self.listing_ids),
                "elapsed_ms": round(self.elapsed_ms, 1), "first_result_ms": self.first_result_ms}


def _category_related(a: str, b: str) -> bool:
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


def select_retailers(db, sq: StructuredQuery, *, keys: list[str] | None = None, limit: int | None = None):
    """(eligible configs, outcomes for retailers that were considered but can't run)."""
    limit = limit or get_settings().discovery_max_retailers
    rows = db.execute(select(Retailer).order_by(Retailer.created_at, Retailer.key)).scalars().all()
    eligible: list[RetailerConfig] = []
    skipped: dict[str, RetailerOutcome] = {}
    wanted = {m.lower() for m in sq.merchants}
    for row in rows:
        cfg = RetailerConfig.from_row(row)
        if keys and cfg.key not in keys:
            continue
        if wanted and not any(w in cfg.key.lower() or w in cfg.name.lower() for w in wanted):
            continue
        if sq.category and cfg.categories and not any(_category_related(sq.category, c) for c in cfg.categories):
            continue
        if sq.region and cfg.region and cfg.region != sq.region:
            continue
        if cfg.status != ConnectorStatus.LIVE.value:
            skipped[cfg.key] = RetailerOutcome(cfg.key, cfg.name, status=cfg.status, detail=row.status_detail or "")
            continue
        if len(eligible) < limit:
            eligible.append(cfg)
    return eligible, skipped


class DiscoverySearch:
    def __init__(self, *, session_factory=SessionLocal, build=None, extractor: Callable[[RawListing, str | None], Extracted] | None = None,
                 settings=None, clock=time.monotonic, enqueue_revalidation: Callable | None = None):
        self.session_factory = session_factory
        self.build = build or connector_registry.build
        if extractor is None:
            from app.discovery.extraction import extract_listing
            extractor = extract_listing
        self.extractor = extractor
        self.settings = settings or get_settings()
        self.clock = clock
        self.enqueue_revalidation = enqueue_revalidation or _enqueue_revalidation

    # ------------------------------------------------------------------ public
    def run(self, sq: StructuredQuery, *, user_id: UUID, on_event: Callable[[dict], None] | None = None,
            cancel: threading.Event | None = None, retailer_keys: list[str] | None = None) -> SearchRun:
        emit = _safe_emitter(on_event)
        cancel = cancel or threading.Event()
        start = self.clock()
        deadline = start + self.settings.discovery_search_deadline_seconds

        with self.session_factory() as db:
            ensure_categories(db)
            eligible, skipped = select_retailers(db, sq, keys=retailer_keys)
        outcomes: dict[str, RetailerOutcome] = dict(skipped)
        for o in skipped.values():
            emit({"type": "retailer", "retailer": o.key, "name": o.name, "status": o.status, "detail": o.detail})
        if not eligible:
            elapsed = (self.clock() - start) * 1000
            run = SearchRun(sq, outcomes, [], elapsed, None)
            emit({"type": "done", "summary": run.summary()})
            return run

        lock = threading.Lock()
        ordered_ids: list[UUID] = []
        first_result: list[float] = []

        def on_results(cfg: RetailerConfig, ids: list[UUID], cache_state: str) -> None:
            with lock:
                fresh = [i for i in ids if i not in ordered_ids]
                ordered_ids.extend(fresh)
                if ids and not first_result:
                    first_result.append((self.clock() - start) * 1000)
            emit({"type": "results", "retailer": cfg.key, "cache": cache_state, "listing_ids": [str(i) for i in ids]})

        pool = ThreadPoolExecutor(max_workers=len(eligible), thread_name_prefix="discover")
        futures = {}
        for cfg in eligible:
            outcome = outcomes[cfg.key] = RetailerOutcome(cfg.key, cfg.name, status="searching")
            emit({"type": "retailer", "retailer": cfg.key, "name": cfg.name, "status": "searching"})
            futures[pool.submit(self._run_retailer, cfg, sq, outcome, user_id, deadline, cancel, on_results, start)] = cfg
        try:
            pending = set(futures)
            while pending:
                remaining = deadline - self.clock()
                if remaining <= 0 or cancel.is_set():
                    break
                done, pending = wait(pending, timeout=min(remaining, 0.25), return_when=FIRST_COMPLETED)
                for f in done:
                    cfg = futures[f]
                    o = outcomes[cfg.key]
                    if (exc := f.exception()) is not None:   # bug in a connector: contained to that retailer
                        o.status, o.detail = "failed", f"internal error: {type(exc).__name__}"
                        log.exception("retailer %s crashed", cfg.key, exc_info=exc)
                    emit({"type": "retailer", "retailer": cfg.key, "name": cfg.name, "status": o.status, "detail": o.detail,
                          "results": len(o.listing_ids), "cache": o.cache})
            for f in pending:   # still running at the deadline / on cancel
                cfg = futures[f]
                o = outcomes[cfg.key]
                o.status = "cancelled" if cancel.is_set() else "timeout"
                o.detail = o.detail or ("search cancelled" if cancel.is_set() else "overall search deadline reached")
                emit({"type": "retailer", "retailer": cfg.key, "name": cfg.name, "status": o.status, "detail": o.detail,
                      "results": len(o.listing_ids), "cache": o.cache})
        finally:
            cancel.set()                       # tell stragglers to stop at their next check
            pool.shutdown(wait=False, cancel_futures=True)

        elapsed = (self.clock() - start) * 1000
        with lock:
            ids = list(ordered_ids)[: self.settings.discovery_max_results]
        run = SearchRun(sq, outcomes, ids, elapsed, first_result[0] if first_result else None)
        emit({"type": "done", "summary": run.summary()})
        return run

    # ------------------------------------------------------------------ one retailer
    def _run_retailer(self, cfg, sq, outcome: RetailerOutcome, user_id, deadline, cancel, on_results, start) -> None:
        t0 = self.clock()
        retailer_deadline = min(deadline, t0 + self.settings.discovery_retailer_timeout_seconds)
        connector = None
        try:
            connector = self.build(cfg, timeout=self.settings.discovery_retailer_timeout_seconds)
            status = connector.configured_status()
            if status is not ConnectorStatus.LIVE:
                outcome.status, outcome.detail = status.value, "connector not ready"
                return
            caps = connector.capabilities()
            req = SearchRequest(
                keywords=sq.keywords or sq.original,
                page_size=min(self.settings.discovery_page_size, caps.max_page_size),
                price_min=sq.budget.min if sq.budget and "price_min" in caps.filters else None,
                price_max=sq.budget.max if sq.budget and "price_max" in caps.filters else None,
                category=sq.category if "category" in caps.filters else None,
            )
            qhash = cache.query_hash(cfg.key, req)
            cursor = None
            states = set()

            def emit_ids(ids, state):
                if not ids:
                    return
                outcome.listing_ids.extend(i for i in ids if i not in outcome.listing_ids)
                if outcome.first_result_ms is None:
                    outcome.first_result_ms = round((self.clock() - start) * 1000, 1)
                on_results(cfg, ids, state)

            max_pages = 1 if caps.pagination == "none" else self.settings.discovery_max_pages
            for page in range(1, max_pages + 1):
                if cancel.is_set():
                    outcome.status, outcome.detail = "cancelled", "search cancelled"
                    return
                if self.clock() >= retailer_deadline:
                    outcome.issues.append({"kind": "timeout", "detail": f"stopped before page {page}"})
                    break
                page_req = replace(req, page=page, cursor=cursor)
                now = utcnow()
                with self.session_factory() as db:
                    row, state = cache.lookup(db, cfg.id, qhash, page, now)
                    if state in ("fresh", "stale"):
                        if row.status == "error":
                            raise ConnectorError(ConnectorErrorKind.UNAVAILABLE, f"failed recently: {(row.error or {}).get('detail', '')}")
                        ids = list(row.listing_ids)
                        has_more = row.has_more
                        cursor = (row.next_cursor or {}).get("cursor")
                        if state == "stale" and not outcome.revalidation_queued:
                            outcome.revalidation_queued = self.enqueue_revalidation(db, cfg, page_req, qhash, user_id)
                    else:
                        state = "live"
                        ids, has_more, cursor = self._live_page(db, connector, cfg, sq, page_req, qhash, page, retailer_deadline,
                                                                cancel, outcome, on_partial=lambda got: emit_ids(got, "live"))
                states.add(state)
                outcome.pages = page
                if state != "live":
                    emit_ids(ids, state)
                if not has_more or len(outcome.listing_ids) >= self.settings.discovery_max_results:
                    break
            outcome.cache = states.pop() if len(states) == 1 else ("mixed" if states else None)
            outcome.status = "ok" if outcome.listing_ids else "empty"
            if outcome.status == "empty" and not outcome.detail:
                outcome.detail = "the retailer returned no products for this search"
        except ConnectorError as exc:
            outcome.status = "timeout" if exc.kind is ConnectorErrorKind.TIMEOUT else (
                "blocked_by_policy" if exc.kind is ConnectorErrorKind.BLOCKED else "failed")
            outcome.detail = f"{exc.kind.value}: {exc.detail}"
            self._cache_error(cfg, qhash if "qhash" in locals() else None, exc)
        except DeadlineExceeded as exc:
            outcome.status, outcome.detail = "timeout", str(exc)
        except BlockedDestination as exc:
            outcome.status, outcome.detail = "blocked_by_policy", str(exc)
        finally:
            outcome.latency_ms = round((self.clock() - t0) * 1000, 1)
            if connector is not None:
                connector.close()

    def _live_page(self, db, connector, cfg, sq, page_req, qhash, page, deadline, cancel, outcome, on_partial=None):
        """1. persist what the search page returned and show it immediately;
        2. fetch product pages (bounded parallelism) for specs/variants,
           re-extract, persist again and notify again (same ids, better data);
        3. matching and review fetches run later in the worker (durable jobs),
           so they never hold up results or lock rows during a search."""
        result = connector.search(page_req, deadline=deadline)
        outcome.issues.extend(i.to_dict() for i in result.issues)
        raws = result.listings
        caps = connector.capabilities()
        items = [(raw, self.extractor(raw, sq.category)) for raw in raws]
        ids = list(dict.fromkeys(upsert_listings(db, retailer_id=cfg.id, items=items, source="search")))
        cache.store(db, retailer_id=cfg.id, qhash=qhash, page=page, query=cache.request_key(cfg.key, page_req),
                    status="ok" if ids else "empty", listing_ids=ids, has_more=result.has_more,
                    next_cursor=result.next_cursor, error=None, now=utcnow(),
                    fresh_seconds=int(cfg.policy.get("cache_fresh_seconds", self.settings.discovery_cache_fresh_seconds)),
                    stale_seconds=int(cfg.policy.get("cache_stale_seconds", self.settings.discovery_cache_stale_seconds)))
        if ids:
            self._queue_matching(db, ids)
            if sq.qualities and caps.reviews and self.settings.discovery_review_fetch_limit:
                self._queue_review_fetches(db, cfg, ids[: self.settings.discovery_review_fetch_limit], outcome)
        db.commit()
        if ids and on_partial:
            on_partial(ids)
        if caps.product_detail and raws and not cancel.is_set():
            detailed = [r for r in self._enrich(connector, raws, deadline, cancel, outcome) if r.detail_fetched]
            if detailed:
                upsert_listings(db, retailer_id=cfg.id, items=[(r, self.extractor(r, sq.category)) for r in detailed], source="detail")
                self._queue_matching(db, ids, suffix="detail")   # identity attributes may now be known
                db.commit()
                if on_partial:
                    on_partial(ids)
        return ids, result.has_more, result.next_cursor

    def _queue_matching(self, db, ids, suffix: str = "") -> None:
        import hashlib
        from app.jobs import queue

        key = hashlib.sha1(",".join(sorted(map(str, ids))).encode()).hexdigest()[:24]
        queue.enqueue(db, job_type="discovery_match_listings", user_id=self._job_user(db), payload={"listing_ids": [str(i) for i in ids]},
                      idempotency_key=f"match:{key}:{suffix}", commit=False)
        from app.knowledge.sync import queue_listing_sync
        queue_listing_sync(db, ids, user_id=self._job_user(db), reason=suffix or "search")

    def _queue_review_fetches(self, db, cfg, listing_ids, outcome) -> None:
        """Quality wishes ("durable", "comfortable") can only be scored from
        evidence, so queue durable review fetches for the top results that
        haven't been fetched in the last 7 days. Runs in the worker; results
        appear on the next results load."""
        from datetime import timedelta
        from app.jobs import queue
        from app.models.discovery import Listing

        cutoff = (utcnow() - timedelta(days=7)).isoformat()
        rows = db.execute(select(Listing.id, Listing.raw).where(Listing.id.in_(listing_ids))).all()
        for lid, raw in rows:
            fetched = (raw or {}).get("reviews_fetched_at")
            if fetched and str(fetched) > cutoff:
                continue
            queue.enqueue(db, job_type="discovery_fetch_reviews", user_id=self._job_user(db), payload={"listing_id": str(lid)},
                          idempotency_key=f"reviews:{lid}", resource_id=str(lid), commit=False)
        outcome.issues.append({"kind": "reviews_queued", "detail": f"review fetch queued for up to {len(rows)} listings"})

    def _job_user(self, db):
        from app.services.current_user import get_or_create_default_user
        return get_or_create_default_user(db).id

    def _enrich(self, connector, raws, deadline, cancel, outcome):
        """Fetch product pages for listings whose search result carried no
        specs, up to `discovery_detail_fetch_limit`, within the deadline.
        Failures keep the search-level data and are recorded as issues."""
        todo = [i for i, raw in enumerate(raws) if not raw.detail_fetched][: self.settings.discovery_detail_fetch_limit]
        if not todo:
            return raws
        out = list(raws)

        def fetch(i):
            if cancel.is_set() or self.clock() >= deadline - 0.5:
                return i, None
            try:
                return i, connector.get_product(raws[i], deadline=deadline)
            except (ConnectorError, DeadlineExceeded) as exc:
                outcome.issues.append({"kind": "detail_failed", "detail": str(exc)[:200], "url": raws[i].url})
                return i, None

        # Bounded per retailer; the HTTP layer additionally caps connections per host.
        with ThreadPoolExecutor(max_workers=min(self.settings.discovery_detail_concurrency, len(todo)), thread_name_prefix="detail") as pool:
            for i, detailed in pool.map(fetch, todo):
                if detailed is not None:
                    out[i] = detailed
        return out

    def _cache_error(self, cfg, qhash, exc: ConnectorError) -> None:
        if qhash is None or exc.kind in (ConnectorErrorKind.NOT_SUPPORTED,):
            return
        try:
            with self.session_factory() as db:
                cache.store(db, retailer_id=cfg.id, qhash=qhash, page=1, query={"retailer": cfg.key}, status="error",
                            listing_ids=[], has_more=False, next_cursor=None, error={"kind": exc.kind.value, "detail": exc.detail[:300]},
                            now=utcnow(), fresh_seconds=0, stale_seconds=0)
                db.commit()
        except Exception:  # noqa: BLE001 - negative caching is best-effort
            log.warning("could not cache failure for %s", cfg.key, exc_info=True)


def ensure_categories(db) -> None:
    """Listings reference categories by FK; mirror the registry if the table
    is behind (first run, or a newly added category)."""
    from sqlalchemy import func
    from app.discovery.categories import sync_categories
    from app.models.discovery import Category

    if db.execute(select(func.count()).select_from(Category)).scalar_one() < len(get_registry().all()):
        sync_categories(db)


def _safe_emitter(on_event):
    def emit(event: dict) -> None:
        if on_event is None:
            return
        try:
            on_event(event)
        except Exception:  # noqa: BLE001 - a broken listener must not break the search
            log.warning("discovery event listener failed", exc_info=True)
    return emit


def _enqueue_revalidation(db, cfg: RetailerConfig, req: SearchRequest, qhash: str, user_id: UUID) -> bool:
    """Durable background refresh of a stale cache page (job type
    discovery_revalidate_query). Idempotent per (query, page)."""
    from app.jobs import queue
    from dataclasses import asdict

    payload = {"retailer_id": str(cfg.id), "request": {k: (str(v) if v is not None and not isinstance(v, (int, str)) else v)
                                                         for k, v in asdict(req).items()}, "query_hash": qhash}
    _, created = queue.enqueue(db, job_type="discovery_revalidate_query", user_id=user_id, payload=payload,
                               idempotency_key=f"dq:{qhash}:{req.page}", resource_id=str(cfg.id))
    return True
