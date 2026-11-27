"""
Research sessions: run a discovery search in the background, stream its
progress, and serve ranked results.

* start_search() records/updates a research_sessions row (the original
  query plus every edited StructuredQuery version), then runs
  DiscoverySearch on a background thread.
* Progress is published two ways:
    - an in-process EventLog per session, replayed and tailed by the SSE
      endpoint (supports Last-Event-ID resume);
    - research_sessions.summary, updated as each retailer finishes, so a
      client connected to another API process (or polling) still sees
      progress. SSE from a different process degrades to a snapshot + poll.
* results() loads the session's listings, computes relevance in SQL,
  gathers review evidence, ranks with the category profile, and groups
  listings that share a canonical product for comparison.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.database.session import SessionLocal
from app.discovery.categories import get_registry
from app.discovery.persistence import utcnow
from app.discovery.query.schema import StructuredQuery
from app.discovery.ranking import SORTS, rank, relevance_scores
from app.discovery.search import DiscoverySearch
from app.models.discovery import Listing, ResearchSession, Retailer

log = logging.getLogger("shopdeck.discovery.service")
EVENT_LOG_TTL_SECONDS = 900


class EventLog:
    """Append-only, in-process event buffer for one search."""

    def __init__(self) -> None:
        self.events: list[dict] = []
        self.done = False
        self.cond = threading.Condition()
        self.created = time.monotonic()

    def append(self, event: dict) -> None:
        with self.cond:
            self.events.append({**event, "seq": len(self.events) + 1})
            if event.get("type") == "done":
                self.done = True
            self.cond.notify_all()

    def wait_after(self, seq: int, timeout: float) -> list[dict]:
        with self.cond:
            if len(self.events) <= seq and not self.done:
                self.cond.wait(timeout)
            return self.events[seq:]


_logs: dict[UUID, EventLog] = {}
_logs_lock = threading.Lock()
_cancels: dict[UUID, threading.Event] = {}


def event_log(session_id: UUID) -> EventLog | None:
    with _logs_lock:
        now = time.monotonic()
        for sid in [s for s, l in _logs.items() if l.done and now - l.created > EVENT_LOG_TTL_SECONDS]:
            _logs.pop(sid, None)
            _cancels.pop(sid, None)
        return _logs.get(session_id)


def start_search(db: Session, *, user_id: UUID, sq: StructuredQuery, retailer_keys: list[str] | None = None,
                 session_id: UUID | None = None, searcher: DiscoverySearch | None = None, background: bool = True) -> ResearchSession:
    now = utcnow()
    session = db.get(ResearchSession, session_id) if session_id else None
    if session is not None and session.user_id != user_id:
        session = None
    structured = sq.model_dump(mode="json")
    if session is None:
        session = ResearchSession(user_id=user_id, original_query=sq.original, category_key=sq.category,
                                  structured=structured, versions=[], status="running", created_at=now, updated_at=now)
        db.add(session)
    else:
        if session.structured != structured:
            session.versions = [*(session.versions or []), session.structured]
        session.structured, session.category_key, session.status, session.updated_at = structured, sq.category, "running", now
    session.summary = {"retailers": [], "listing_ids": [], "retailer_keys": retailer_keys}
    db.commit()
    db.refresh(session)

    log_ = EventLog()
    cancel = threading.Event()
    with _logs_lock:
        old = _cancels.get(session.id)
        if old:
            old.set()                      # a new run of the same session supersedes the old one
        _logs[session.id] = log_
        _cancels[session.id] = cancel
    searcher = searcher or DiscoverySearch()
    sid = session.id

    def on_event(event: dict) -> None:
        log_.append(event)
        if event.get("type") == "retailer" and event.get("status") not in ("searching",):
            _update_summary(sid, retailer=event)

    def run() -> None:
        try:
            result = searcher.run(sq, user_id=user_id, on_event=on_event, cancel=cancel, retailer_keys=retailer_keys)
            _finish(sid, result.summary(), [str(i) for i in result.listing_ids], "done")
        except Exception as exc:  # noqa: BLE001
            log.exception("discovery search %s failed", sid)
            _finish(sid, {"error": type(exc).__name__}, [], "failed")
            log_.append({"type": "done", "summary": {"error": "search failed"}})

    if background:
        threading.Thread(target=run, name=f"discover-{sid}", daemon=True).start()
    else:
        run()
    return session


def cancel_search(session_id: UUID) -> bool:
    ev = _cancels.get(session_id)
    if ev:
        ev.set()
        return True
    return False


def _update_summary(session_id: UUID, *, retailer: dict) -> None:
    try:
        with SessionLocal() as s:
            row = s.execute(select(ResearchSession).where(ResearchSession.id == session_id).with_for_update()).scalar_one_or_none()
            if row is None:
                return
            summary = dict(row.summary or {})
            others = [r for r in summary.get("retailers", []) if r.get("key") != retailer.get("retailer")]
            summary["retailers"] = [*others, {"key": retailer.get("retailer"), "name": retailer.get("name"),
                                              "status": retailer.get("status"), "detail": retailer.get("detail"),
                                              "results": retailer.get("results"), "cache": retailer.get("cache")}]
            row.summary, row.updated_at = summary, utcnow()
            s.commit()
    except Exception:  # noqa: BLE001 - progress persistence is best-effort
        log.warning("could not persist progress for %s", session_id, exc_info=True)


def _finish(session_id: UUID, summary: dict, listing_ids: list[str], status: str) -> None:
    with SessionLocal() as s:
        row = s.get(ResearchSession, session_id)
        if row is None:
            return
        row.summary = {**(row.summary or {}), **summary, "listing_ids": listing_ids}
        row.status, row.updated_at = status, utcnow()
        s.commit()


# ------------------------------------------------------------------ results

def serialize_listing(l: Listing, retailers: dict[UUID, Retailer]) -> dict:
    r = retailers.get(l.retailer_id)
    return {
        "id": str(l.id), "title": l.title, "brand": l.brand, "url": l.url, "images": (l.images or [])[:4],
        "retailer": {"key": r.key, "name": r.name} if r else None, "seller": l.seller,
        "price": float(l.price_min) if l.price_min is not None else None,
        "price_max": float(l.price_max) if l.price_max is not None else None, "currency": l.currency,
        "availability": l.availability, "category": l.category_key, "attributes": l.attrs or {},
        "canonical_product_id": str(l.canonical_product_id) if l.canonical_product_id else None,
        "last_checked_at": (l.last_checked_at or l.last_fetched_at).isoformat() + "Z" if (l.last_checked_at or l.last_fetched_at) else None,
        "first_seen_at": l.first_seen_at.isoformat() + "Z" if l.first_seen_at else None,
        "gone": l.gone_at is not None, "extraction": l.extraction_status,
        "variants": [{"id": str(v.id), "axes": v.axes, "price": float(v.price) if v.price is not None else None,
                      "availability": v.availability} for v in (l.variants or [])[:40]],
    }


def session_listing_ids(session: ResearchSession) -> list[UUID]:
    """The listings a research session found: the stored result set, or,
    while it is still running, what has been emitted so far."""
    ids = [UUID(i) for i in (session.summary or {}).get("listing_ids", [])]
    if not ids and session.status == "running":
        log_ = event_log(session.id)
        if log_:
            ids = list(dict.fromkeys(UUID(i) for e in log_.events if e.get("type") == "results" for i in e["listing_ids"]))
    return ids


def results(db: Session, session: ResearchSession, *, sort: str = "best", limit: int = 60, offset: int = 0,
            include_partial: bool = True) -> dict:
    settings = get_settings()
    sort = sort if sort in SORTS else "best"
    sq = StructuredQuery.model_validate(session.structured)
    ids = session_listing_ids(session)
    listings = db.execute(select(Listing).options(selectinload(Listing.variants)).where(Listing.id.in_(ids))).scalars().all() if ids else []
    retailers = {r.id: r for r in db.execute(select(Retailer)).scalars()}
    for l in listings:
        l.retailer = retailers.get(l.retailer_id)

    from app.discovery.reviews import evidence_for
    evidence = evidence_for(db, [l.id for l in listings], sq)
    ranked, excluded = rank(listings, sq, relevance=relevance_scores(db, [l.id for l in listings], sq.keywords or sq.original),
                            evidence=evidence, now=utcnow(), fresh_seconds=settings.discovery_cache_fresh_seconds,
                            stale_seconds=settings.discovery_cache_stale_seconds, sort=sort)
    if not include_partial:
        ranked = [r for r in ranked if r.evaluation.status == "match"]
    page = ranked[offset: offset + limit]
    groups: dict[str, list[str]] = defaultdict(list)
    for r in ranked:
        if r.listing.canonical_product_id:
            groups[str(r.listing.canonical_product_id)].append(str(r.listing.id))

    spec = get_registry().maybe(sq.category)
    return {
        "session": serialize_session(session),
        "query": sq.model_dump(mode="json"),
        "comparison_attributes": list(spec.comparison) if spec else [],
        "total": len(ranked),
        "counts": {"match": sum(r.evaluation.status == "match" for r in ranked),
                   "partial": sum(r.evaluation.status == "partial" for r in ranked),
                   "excluded": sum(excluded.values())},
        "excluded_reasons": excluded,
        "results": [{**serialize_listing(r.listing, retailers), "ranking": r.to_dict()} for r in page],
        "same_product_groups": {k: v for k, v in groups.items() if len(v) > 1},
        "sort": sort,
    }


def serialize_session(s: ResearchSession) -> dict:
    return {"id": str(s.id), "original_query": s.original_query, "category": s.category_key, "status": s.status,
            "summary": {k: v for k, v in (s.summary or {}).items() if k != "listing_ids"},
            "versions": len(s.versions or []), "created_at": s.created_at.isoformat() + "Z", "updated_at": s.updated_at.isoformat() + "Z"}
