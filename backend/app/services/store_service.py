"""
Orchestration for the store lifecycle: add, refresh, remove. This is
where the "one broken store must never crash the app" rule actually
lives — every external call is wrapped and turned into a status/
status_detail on the Store row rather than an exception that bubbles up.

Refresh reliability model (details in docs/architecture.md):

* Run identity — every refresh is a StoreRefresh row; its id is the run id.
  Products written by a run get `last_seen_run_id = run id`.
* Claim + fencing — a refresh must first claim the store by setting
  `stores.current_refresh_id` to its run id under a row lock. A second
  concurrent refresh finds the claim held and records itself as SKIPPED.
  Every later write is conditional on still holding the claim, so a run
  presumed dead (claim older than refresh_claim_timeout_minutes) and taken
  over can never overwrite the newer run.
* Two kinds of transaction —
    - short status commits (claim, progress stages, failure terminal state)
      on the caller's session;
    - ONE catalogue transaction on a separate session that upserts the
      fetched products, applies (or withholds) deactivation, and sets the
      final READY/DEGRADED status + refresh result *in the same commit*.
      So READY/SUCCESS can never be visible without the catalogue it
      describes, and a failure rolls back every product write of the run.
* Deactivation only after a validated complete fetch — see
  `_decide_deactivation`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlparse
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.store import Store, StoreStatus, StoreRefresh, RefreshResult, ConnectorType, SourceKind
from app.models.product import Product, Tag, ProductVariant, Availability, product_tags
from app.parsers.base import StoreUnavailable, FetchResult, NormalizedProduct
from app.parsers.factory import detect_connector, build_connector
from app.search.semantic import EMBEDDING_MODEL, embed_text, embed_texts

settings = get_settings()
logger = logging.getLogger("shopdeck.refresh")


class DeckFullError(Exception):
    pass


class DuplicateStoreError(Exception):
    pass


class StoreNotFoundError(Exception):
    pass


class RefreshSuperseded(Exception):
    """This run no longer holds the store's claim (taken over after being
    presumed dead, or the store was removed). It must not write anything."""


_KIND_BY_CONNECTOR = {
    ConnectorType.SHOPIFY_JSON: SourceKind.SHOPPING,
    ConnectorType.JSONLD: SourceKind.SHOPPING,
    ConnectorType.GENERIC_HTML: SourceKind.SHOPPING,
    ConnectorType.GITHUB: SourceKind.DEVELOPER,
}

RUNNING_STATUSES = (
    StoreStatus.CONNECTING,
    StoreStatus.SCANNING,
    StoreStatus.PARSING,
    StoreStatus.NORMALIZING,
    StoreStatus.INDEXING,
)

_MAX_DETAIL_CHARS = 500


def _domain_of(url: str) -> str:
    parsed = urlparse(url)
    return (parsed.netloc or parsed.path).lower().removeprefix("www.")


def add_store(db: Session, *, user_id: UUID, url: str) -> Store:
    domain = _domain_of(url)

    current_count = db.query(Store).filter(Store.user_id == user_id).count()
    if current_count >= settings.max_stores_per_deck:
        raise DeckFullError(f"Deck is full ({settings.max_stores_per_deck} stores max)")

    existing = db.query(Store).filter(Store.user_id == user_id, Store.domain == domain).first()
    if existing:
        raise DuplicateStoreError("This store is already in your deck")

    connector_type, check_result = detect_connector(
        url, timeout=settings.request_timeout_seconds, user_agent=settings.request_user_agent
    )

    if connector_type is None:
        # Still create the row so the UI can show a clear failure state
        # rather than silently rejecting the URL.
        store = Store(
            user_id=user_id,
            name=domain,
            url=url,
            domain=domain,
            status=StoreStatus.FAILED,
            status_detail="Couldn't find product data on this site (no supported store format detected)",
        )
        db.add(store)
        db.commit()
        db.refresh(store)
        return store

    store = Store(
        user_id=user_id,
        name=check_result.store_name or domain,
        url=url,
        domain=domain,
        connector_type=connector_type,
        kind=_KIND_BY_CONNECTOR.get(connector_type, SourceKind.SHOPPING),
        logo_url=check_result.logo_url,
        banner_url=check_result.banner_url,
        accent_color=check_result.accent_color,
        status=StoreStatus.PENDING,
    )
    db.add(store)
    db.commit()
    db.refresh(store)

    # Caller is responsible for triggering the actual refresh (typically as
    # a background task) so the API can return immediately and the
    # frontend can poll real status transitions instead of a fake delay.
    return store


def remove_store(db: Session, *, user_id: UUID, store_id: UUID) -> None:
    store = db.query(Store).filter(Store.id == store_id, Store.user_id == user_id).first()
    if not store:
        raise StoreNotFoundError()
    db.delete(store)  # cascades to products, variants, refreshes
    db.commit()


# --------------------------------------------------------------------------
# Refresh
# --------------------------------------------------------------------------

@dataclass
class _Decision:
    deactivate: bool
    result: RefreshResult
    reason: str | None


def refresh_store(db: Session, *, store_id: UUID, user_id: UUID, job_id: UUID | None = None) -> StoreRefresh:
    """
    Fetch the store's catalogue and apply it. Always leaves the StoreRefresh
    row in a terminal state (SUCCESS / PARTIAL / FAILED / SKIPPED) and the
    store out of the running statuses — unless the database itself is
    unreachable or the process dies mid-run; then the claim expires after
    refresh_claim_timeout_minutes and the next refresh takes over.
    """
    store = db.query(Store).filter(Store.id == store_id, Store.user_id == user_id).first()
    if not store:
        raise StoreNotFoundError()
    connector_type, store_url = store.connector_type, store.url

    run_id = _claim(db, store_id, job_id=job_id)
    refresh = db.get(StoreRefresh, run_id)
    if refresh.result == RefreshResult.SKIPPED:
        return refresh

    fetch: FetchResult | None = None
    try:
        _set_progress(db, store_id, run_id, StoreStatus.SCANNING)
        connector = build_connector(
            connector_type, store_url,
            timeout=settings.request_timeout_seconds,
            user_agent=settings.request_user_agent,
        )
        _set_progress(db, store_id, run_id, StoreStatus.PARSING)
        fetch = connector.fetch_products(limit=settings.max_products_per_store)

        _set_progress(db, store_id, run_id, StoreStatus.NORMALIZING)
        products, duplicates = _dedupe(fetch.products)

        _set_progress(db, store_id, run_id, StoreStatus.INDEXING)
        _write_catalogue(
            db.get_bind(), store_id=store_id, run_id=run_id,
            fetch=fetch, products=products, duplicates=duplicates,
        )
    except StoreUnavailable as exc:
        _finish_failed(db, store_id, run_id, f"Temporarily unavailable: {exc}", fetch=fetch)
    except RefreshSuperseded as exc:
        logger.warning("Refresh %s of store %s superseded: %s", run_id, store_id, exc)
        _finish_failed(db, store_id, run_id, f"Superseded: {exc}", fetch=fetch, superseded=True)
    except Exception as exc:  # noqa: BLE001 - last line of defense per the reliability requirement
        logger.exception("Refresh %s of store %s failed", run_id, store_id)
        _finish_failed(db, store_id, run_id, f"Unexpected error during refresh: {_one_line(exc)}", fetch=fetch)

    db.expire_all()
    return db.get(StoreRefresh, run_id)


def enqueue_refresh(db: Session, *, store_id: UUID, user_id: UUID):
    """
    Queue a durable refresh job for the worker. Idempotent per store: while a
    refresh job for this store is pending or running, repeat requests return
    that job instead of queueing another. Returns (job, created).
    """
    from app.jobs import queue

    return queue.enqueue(
        db, job_type="store_refresh", user_id=user_id, payload={"store_id": str(store_id)},
        idempotency_key=f"store_refresh:{store_id}", resource_id=str(store_id),
    )


def _claim(db: Session, store_id: UUID, *, job_id: UUID | None = None) -> UUID:
    """
    Record a new run and try to take the store's claim, atomically.

    The store row is locked (FOR NO KEY UPDATE) for the duration of this
    short transaction, so two concurrent claimers serialize: the second sees
    the first's committed claim and records itself as SKIPPED. A claim older
    than refresh_claim_timeout_minutes is treated as abandoned (its run is
    closed out as FAILED) and taken over. A store left in a running status
    with no claim at all — the stuck state the pre-fencing code could leave
    behind — is claimable immediately.

    Job re-delivery: if the claim is held by a run started by an earlier
    attempt of the *same job*, that attempt has lost its job lease (that is
    the only way the job gets re-delivered), so it is taken over at once
    instead of waiting out the claim timeout. If the old attempt is in fact
    still running, the fencing token keeps it from writing.
    """
    db.rollback()  # never piggy-back on whatever the caller's session had open
    now = datetime.utcnow()
    run_id = uuid4()
    stale_before = now - timedelta(minutes=settings.refresh_claim_timeout_minutes)

    row = db.execute(
        select(Store.status, Store.current_refresh_id, Store.last_refresh_started_at)
        .where(Store.id == store_id)
        .with_for_update(key_share=True)
    ).one_or_none()
    if row is None:
        db.rollback()
        raise StoreNotFoundError()

    claim_held = (
        row.status in RUNNING_STATUSES
        and row.current_refresh_id is not None
        and row.last_refresh_started_at is not None
        and row.last_refresh_started_at >= stale_before
    )
    takeover_reason = f"Abandoned: claim expired after {settings.refresh_claim_timeout_minutes} minutes and was taken over"
    if claim_held and job_id is not None:
        holder_job = db.execute(
            select(StoreRefresh.job_id).where(StoreRefresh.id == row.current_refresh_id)
        ).scalar_one_or_none()
        if holder_job == job_id:
            claim_held = False
            takeover_reason = "Abandoned: an earlier attempt of the same job lost its lease; the retry took over"

    db.add(StoreRefresh(id=run_id, store_id=store_id, started_at=now, job_id=job_id))
    if claim_held:
        db.flush()
        db.execute(
            update(StoreRefresh).where(StoreRefresh.id == run_id).values(
                result=RefreshResult.SKIPPED,
                finished_at=now,
                error_message="Another refresh of this store is already in progress",
            ).execution_options(synchronize_session=False)
        )
        db.commit()
        return run_id

    if row.current_refresh_id is not None:
        # The previous holder is presumed dead; close its run out honestly.
        db.execute(
            update(StoreRefresh)
            .where(StoreRefresh.id == row.current_refresh_id, StoreRefresh.finished_at.is_(None))
            .values(
                result=RefreshResult.FAILED,
                finished_at=now,
                error_message=takeover_reason,
            ).execution_options(synchronize_session=False)
        )
    db.execute(
        update(Store).where(Store.id == store_id).values(
            status=StoreStatus.CONNECTING,
            current_refresh_id=run_id,
            last_refresh_started_at=now,
        ).execution_options(synchronize_session=False)
    )
    db.commit()
    return run_id


def _set_progress(db: Session, store_id: UUID, run_id: UUID, status: StoreStatus) -> None:
    """Short, fenced status commit that drives the frontend's stage display."""
    result = db.execute(
        update(Store)
        .where(Store.id == store_id, Store.current_refresh_id == run_id)
        .values(status=status)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    if result.rowcount == 0:
        raise RefreshSuperseded("this run no longer holds the store's refresh claim")


def _write_catalogue(
    bind,
    *,
    store_id: UUID,
    run_id: UUID,
    fetch: FetchResult,
    products: list[NormalizedProduct],
    duplicates: int,
) -> dict:
    """
    The catalogue transaction. Either everything below commits together —
    product upserts, deactivation (if allowed), product_count, final store
    status and the refresh-run result — or none of it does.

    Runs on its own Session (same engine as the caller) so a failure here
    can be rolled back without touching the caller's session, and the
    caller can still write the terminal FAILED state afterwards.
    """
    session = Session(bind=bind, autoflush=False, expire_on_commit=False)
    started = time.perf_counter()
    try:
        # Lock the store row for the whole write. Serializes catalogue writers
        # for this store and makes the fencing check atomic with the writes.
        store = session.execute(
            select(Store).where(Store.id == store_id).with_for_update(key_share=True)
        ).scalar_one_or_none()
        if store is None:
            raise RefreshSuperseded("the store was removed during the refresh")
        if store.current_refresh_id != run_id:
            raise RefreshSuperseded("another run took over the store's refresh claim")

        previously_active = _count_active(session, store_id)

        tags_by_name = _ensure_tags(session, products)
        writer = _write_products_orm if settings.ingest_write_path == "orm" else _write_products_bulk
        write_stats = writer(session, store_id=store_id, run_id=run_id, products=products, tags_by_name=tags_by_name)
        session.flush()

        not_seen_active = session.execute(
            select(func.count()).select_from(Product).where(
                Product.store_id == store_id,
                Product.is_active.is_(True),
                Product.last_seen_run_id.is_distinct_from(run_id),
            )
        ).scalar_one()

        decision = _decide_deactivation(
            fetch=fetch, fetched=len(products), previously_active=previously_active, not_seen_active=not_seen_active,
        )

        deactivated = 0
        if decision.deactivate and not_seen_active:
            deactivated = session.execute(
                update(Product)
                .where(
                    Product.store_id == store_id,
                    Product.is_active.is_(True),
                    Product.last_seen_run_id.is_distinct_from(run_id),
                )
                .values(is_active=False)
                .execution_options(synchronize_session=False)
            ).rowcount

        active_after = _count_active(session, store_id)
        now = datetime.utcnow()

        store.product_count = active_after
        store.current_refresh_id = None
        if decision.result == RefreshResult.SUCCESS:
            store.status = StoreStatus.READY
            store.status_detail = None
            store.last_refresh_succeeded_at = now
        else:
            store.status = StoreStatus.DEGRADED if active_after else StoreStatus.FAILED
            store.status_detail = decision.reason

        # Product knowledge documents for RAG are rebuilt from the committed
        # catalogue by a durable job (outbox: exists only if this commits).
        from app.knowledge.sync import queue_store_sync
        queue_store_sync(session, store_id=store_id, user_id=store.user_id, run_id=run_id)

        refresh = session.get(StoreRefresh, run_id)
        refresh.finished_at = now
        refresh.result = decision.result
        refresh.fetch_complete = fetch.complete
        refresh.products_found = len(fetch.products)
        refresh.products_updated = len(products)
        refresh.products_deactivated = deactivated
        refresh.error_message = None if decision.result == RefreshResult.SUCCESS else decision.reason
        refresh.diagnostics = {
            **fetch.diagnostics(),
            "duplicates_dropped": duplicates,
            "previously_active": previously_active,
            "not_seen_active": not_seen_active,
            "deactivation_applied": decision.deactivate,
            "decision_reason": decision.reason,
            "write_path": settings.ingest_write_path,
            **write_stats,
        }

        session.commit()
        try:
            from app.observability.metrics import record_refresh_write
            record_refresh_write(settings.ingest_write_path, time.perf_counter() - started,
                                 write_stats["products_changed"], write_stats["products_unchanged"])
        except Exception:  # noqa: BLE001 - metrics never affect a committed refresh
            logger.debug("metrics unavailable", exc_info=True)
        return write_stats
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def _decide_deactivation(*, fetch: FetchResult, fetched: int, previously_active: int, not_seen_active: int) -> _Decision:
    """
    Deactivation is the only destructive step of a refresh, so it needs
    positive evidence. Every branch that withholds it keeps the previous
    active catalogue and reports PARTIAL — never SUCCESS.
    """
    if not fetch.complete:
        return _Decision(False, RefreshResult.PARTIAL, _clip_text(
            f"Partial refresh ({fetch.summary()}); fetched products were updated, the previous catalogue was kept active"
        ))
    if fetched == 0 and previously_active > 0:
        return _Decision(False, RefreshResult.PARTIAL, (
            f"The store returned zero products; kept the previous {previously_active} active products "
            "(an empty catalogue is not treated as a delisting)"
        ))
    if not_seen_active == 0:
        return _Decision(True, RefreshResult.SUCCESS, None)

    ratio = settings.refresh_shrink_guard_ratio
    if previously_active >= settings.refresh_shrink_guard_min_products and not_seen_active / previously_active > ratio:
        return _Decision(False, RefreshResult.PARTIAL, (
            f"Shrink guard: this refresh would deactivate {not_seen_active} of {previously_active} active products "
            f"(more than {ratio:.0%}); nothing was deactivated. Fetched products were updated."
        ))
    return _Decision(True, RefreshResult.SUCCESS, None)


def _finish_failed(
    db: Session,
    store_id: UUID,
    run_id: UUID,
    message: str,
    *,
    fetch: FetchResult | None,
    superseded: bool = False,
) -> None:
    """
    Terminal state for a run whose catalogue transaction did not commit.
    Starts with a rollback so a session left in an aborted transaction can't
    block this write. A superseded run closes its own refresh row but never
    touches the store (it belongs to the newer run now).
    """
    message = _clip_text(message)
    try:
        db.rollback()
        now = datetime.utcnow()
        values = dict(result=RefreshResult.FAILED, finished_at=now, error_message=message)
        if fetch is not None:
            values.update(fetch_complete=fetch.complete, products_found=len(fetch.products), diagnostics=fetch.diagnostics())
        db.execute(
            update(StoreRefresh).where(StoreRefresh.id == run_id).values(**values)
            .execution_options(synchronize_session=False)
        )
        if not superseded:
            active = _count_active(db, store_id)
            db.execute(
                update(Store)
                .where(Store.id == store_id, Store.current_refresh_id == run_id)
                .values(
                    status=StoreStatus.DEGRADED if active else StoreStatus.FAILED,
                    status_detail=message,
                    current_refresh_id=None,
                )
                .execution_options(synchronize_session=False)
            )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logger.critical(
            "Could not record the terminal state of refresh %s for store %s; its claim will expire after %s minutes",
            run_id, store_id, settings.refresh_claim_timeout_minutes, exc_info=True,
        )


def _count_active(session: Session, store_id: UUID) -> int:
    return session.execute(
        select(func.count()).select_from(Product).where(Product.store_id == store_id, Product.is_active.is_(True))
    ).scalar_one()


# --------------------------------------------------------------------------
# Normalized product -> rows
# --------------------------------------------------------------------------

def _max_len(column) -> int | None:
    return getattr(column.type, "length", None)


def _fit(column, value):
    """Clip strings to the column's declared length. Postgres rejects
    over-long varchar values outright, and one long tag used to abort the
    whole refresh (and, before this change, leave the store stuck)."""
    limit = _max_len(column)
    if isinstance(value, str) and limit is not None and len(value) > limit:
        return value[:limit]
    return value


def _bounded_source_id(source_id: str) -> str:
    """Identity must stay stable and unique, so an over-long source_id is
    shortened with a digest suffix rather than plainly truncated."""
    limit = _max_len(Product.__table__.c.source_id)
    if limit is None or len(source_id) <= limit:
        return source_id
    digest = hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:16]
    return f"{source_id[: limit - 17]}:{digest}"


def _clean_tags(tags) -> list[str]:
    cleaned = (_fit(Tag.__table__.c.name, t.strip()) for t in tags if isinstance(t, str) and t.strip())
    return list(dict.fromkeys(cleaned))  # dedupe after clipping, preserve order


def _dedupe(products: list[NormalizedProduct]) -> tuple[list[NormalizedProduct], int]:
    """One row per source_id per run (first occurrence wins). JSON-LD falls
    back to the product name as its id, so collisions are real."""
    seen: set[str] = set()
    unique: list[NormalizedProduct] = []
    for product in products:
        key = _bounded_source_id(product.source_id)
        if key in seen:
            continue
        seen.add(key)
        unique.append(product)
    return unique, len(products) - len(unique)


def _ensure_tags(session: Session, products: list[NormalizedProduct]) -> dict[str, Tag]:
    """
    Get-or-create every tag of the run with INSERT ... ON CONFLICT DO NOTHING,
    in sorted order. Tags are global (unique by name), so two different
    stores refreshing concurrently can create the same tag: the old
    SELECT-then-INSERT failed one of them with a unique violation, and
    inserting in arbitrary order could deadlock. Sorted, conflict-tolerant
    inserts avoid both.
    """
    names = sorted({name for p in products for name in _clean_tags(p.tags)})
    if not names:
        return {}
    session.execute(
        pg_insert(Tag).values([{"id": uuid4(), "name": n} for n in names]).on_conflict_do_nothing(index_elements=["name"])
    )
    return {tag.name: tag for tag in session.execute(select(Tag).where(Tag.name.in_(names))).scalars()}


@dataclass
class _Prepared:
    """One normalized product, clipped to column sizes and hashed. Shared by
    both write paths so they produce identical rows."""
    source_id: str
    row: dict
    variants: list[dict]
    tags: list[str]
    content_hash: str
    embed_input: str


# Bump when the hashed shape changes, so every product is rewritten once.
_CONTENT_HASH_VERSION = 1


def _prepare(normalized: NormalizedProduct) -> _Prepared:
    cols = Product.__table__.c
    vcols = ProductVariant.__table__.c
    source_id = _bounded_source_id(normalized.source_id)
    row = {
        "name": _fit(cols.name, normalized.name),
        "description": normalized.description,
        "brand": _fit(cols.brand, normalized.brand),
        "price": normalized.price,
        "currency": _fit(cols.currency, normalized.currency),
        "images": list(normalized.images or []),
        "original_url": normalized.product_url,
        "availability": normalized.availability.value,
        "raw_attributes": normalized.raw_attributes,
    }
    variants = [{
        "label": _fit(vcols.label, v.label),
        "size": _fit(vcols.size, v.size),
        "color": _fit(vcols.color, v.color),
        "price": v.price,
        "availability": v.availability.value,
        "source_variant_id": _fit(vcols.source_variant_id, v.source_variant_id),
    } for v in normalized.variants]
    tags = _clean_tags(normalized.tags)
    digest = hashlib.sha256(json.dumps(
        [_CONTENT_HASH_VERSION, EMBEDDING_MODEL, source_id, row, variants, tags],
        sort_keys=True, default=str, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    embed_input = f"{normalized.name} {normalized.brand or ''} {normalized.description or ''} {' '.join(normalized.tags)}"
    return _Prepared(source_id, row, variants, tags, digest, embed_input)


def _write_products_bulk(session: Session, *, store_id: UUID, run_id: UUID, products, tags_by_name) -> dict:
    """
    Set-based write path (default).

    1. One query loads (source_id -> id, content_hash, availability) for the store.
    2. Unchanged products (same content hash) only get their run marker and
       activity flag touched, one UPDATE per chunk: no re-embedding and no
       variant/tag rewrite.
    3. New/changed products are written in batches of `ingest_batch_size`:
       batch-embedded, then INSERT ... ON CONFLICT (store_id, source_id)
       DO UPDATE ... RETURNING id, then their variants and tag links are
       replaced with one DELETE + multi-row INSERTs.
    All inside the caller's catalogue transaction.
    """
    prepared = [_prepare(p) for p in products]
    existing = {
        r.source_id: r for r in session.execute(
            select(Product.id, Product.source_id, Product.content_hash, Product.availability).where(Product.store_id == store_id)
        )
    }
    now = datetime.utcnow()
    unchanged_ids: list[UUID] = []
    changed: list[tuple[_Prepared, object]] = []
    for item in prepared:
        current = existing.get(item.source_id)
        if current is not None and current.content_hash == item.content_hash:
            unchanged_ids.append(current.id)
        else:
            changed.append((item, current))

    products_table = Product.__table__
    for chunk in _chunks(unchanged_ids, 5000):
        session.execute(
            update(products_table).where(products_table.c.id.in_(chunk))
            .values(is_active=True, last_seen=now, last_seen_run_id=run_id)
        )

    restocked: list[UUID] = []
    for batch in _chunks(changed, max(1, settings.ingest_batch_size)):
        ids = _bulk_upsert_batch(session, store_id=store_id, run_id=run_id, batch=batch, tags_by_name=tags_by_name, now=now)
        for item, current in batch:
            if (current is not None and current.availability == Availability.OUT_OF_STOCK.value
                    and item.row["availability"] == Availability.IN_STOCK.value):
                restocked.append(ids[item.source_id])

    return {
        "products_changed": len(changed),
        "products_unchanged": len(unchanged_ids),
        "alerts_queued": _queue_back_in_stock_alerts(session, restocked),
    }


def _bulk_upsert_batch(session: Session, *, store_id: UUID, run_id: UUID, batch, tags_by_name, now) -> dict[str, UUID]:
    products_table = Product.__table__
    variants_table = ProductVariant.__table__
    embeddings = embed_texts([item.embed_input for item, _ in batch])
    rows = [{
        **item.row,
        "id": uuid4(),
        "store_id": store_id,
        "source_id": item.source_id,
        "content_hash": item.content_hash,
        "embedding": embedding,
        "embedding_model": EMBEDDING_MODEL,
        "is_active": True,
        "first_seen": now,
        "last_seen": now,
        "last_updated": now,
        "last_seen_run_id": run_id,
    } for (item, _), embedding in zip(batch, embeddings)]
    stmt = pg_insert(products_table).values(rows)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_product_store_source",
        set_={c: stmt.excluded[c] for c in (
            "name", "description", "brand", "price", "currency", "images", "original_url", "availability",
            "raw_attributes", "content_hash", "embedding", "embedding_model", "is_active", "last_seen",
            "last_updated", "last_seen_run_id",
        )},
    ).returning(products_table.c.id, products_table.c.source_id)
    ids = {r.source_id: r.id for r in session.execute(stmt)}
    product_ids = list(ids.values())

    session.execute(variants_table.delete().where(variants_table.c.product_id.in_(product_ids)))
    variant_rows = [{"id": uuid4(), "product_id": ids[item.source_id], **v} for item, _ in batch for v in item.variants]
    for chunk in _chunks(variant_rows, 2000):
        session.execute(variants_table.insert().values(chunk))

    session.execute(product_tags.delete().where(product_tags.c.product_id.in_(product_ids)))
    tag_rows = [{"product_id": ids[item.source_id], "tag_id": tags_by_name[t].id}
                for item, _ in batch for t in item.tags if t in tags_by_name]
    for chunk in _chunks(tag_rows, 5000):
        session.execute(pg_insert(product_tags).values(chunk).on_conflict_do_nothing())
    return ids


def _write_products_orm(session: Session, *, store_id: UUID, run_id: UUID, products, tags_by_name) -> dict:
    """The original row-by-row ORM write path. Kept, selectable with
    INGEST_WRITE_PATH=orm, as the benchmark baseline and as a parity oracle
    for the bulk path."""
    restocked = []
    for normalized in products:
        product_id = _upsert_product(session, store_id=store_id, normalized=normalized, run_id=run_id, tags_by_name=tags_by_name)
        if product_id is not None:
            restocked.append(product_id)
    return {
        "products_changed": len(products),
        "products_unchanged": 0,
        "alerts_queued": _queue_back_in_stock_alerts(session, restocked),
    }


def _upsert_product(
    session: Session,
    *,
    store_id: UUID,
    normalized: NormalizedProduct,
    run_id: UUID,
    tags_by_name: dict[str, Tag],
) -> UUID | None:
    """Write one product (ORM path). Returns the product id if it just came
    back in stock, else None."""
    item = _prepare(normalized)
    product = session.execute(
        select(Product).where(Product.store_id == store_id, Product.source_id == item.source_id)
    ).scalar_one_or_none()

    was_out_of_stock = product is not None and product.availability == Availability.OUT_OF_STOCK.value
    now = datetime.utcnow()

    if product is None:
        product = Product(store_id=store_id, source_id=item.source_id, first_seen=now)
        session.add(product)

    for key, value in item.row.items():
        setattr(product, key, value)
    product.is_active = True
    product.last_seen = now
    product.last_updated = now
    product.last_seen_run_id = run_id
    product.content_hash = item.content_hash
    product.embedding = embed_text(item.embed_input)
    product.embedding_model = EMBEDDING_MODEL

    session.flush()  # ensure product.id is available for variant/tag FK use

    for existing_variant in list(product.variants):
        session.delete(existing_variant)
    for v in item.variants:
        session.add(ProductVariant(product_id=product.id, **v))

    product.tags = [tags_by_name[name] for name in item.tags if name in tags_by_name]

    if was_out_of_stock and product.availability == Availability.IN_STOCK.value:
        return product.id
    return None


def _queue_back_in_stock_alerts(session: Session, product_ids: list[UUID]) -> int:
    """
    Transactional outbox for back-in-stock emails: matching alerts are marked
    triggered AND an `alert_email` job is enqueued for each, inside the
    catalogue transaction. If the refresh rolls back, neither happens; if it
    commits, the worker delivers the email with retries. Delivery is
    at-least-once (a worker crash after sending but before completing the
    job re-sends); the idempotency key prevents duplicate queued emails.
    """
    if not product_ids:
        return 0
    from app.jobs import queue
    from app.models.engagement import Alert, AlertCondition

    rows = session.execute(
        select(Alert, Product.name, Product.original_url)
        .join(Product, Product.id == Alert.product_id)
        .where(
            Alert.product_id.in_(product_ids),
            Alert.condition == AlertCondition.BACK_IN_STOCK.value,
            Alert.enabled.is_(True),
            Alert.triggered_at.is_(None),
        )
        .with_for_update(of=Alert)
    ).all()
    now = datetime.utcnow()
    for alert, name, url in rows:
        alert.triggered_at = now
        alert.enabled = False
        queue.enqueue(
            session, job_type="alert_email", user_id=alert.user_id,
            payload={"alert_id": str(alert.id), "email": alert.email, "product_name": name, "product_url": url},
            idempotency_key=f"alert:{alert.id}", resource_id=str(alert.id), commit=False,
        )
    return len(rows)


def _chunks(items: list, size: int):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def _one_line(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    return text[0] if text else type(exc).__name__


def _clip_text(text: str) -> str:
    return text if len(text) <= _MAX_DETAIL_CHARS else text[: _MAX_DETAIL_CHARS - 1] + "…"
