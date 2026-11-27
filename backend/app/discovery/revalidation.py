"""
Scheduled price/availability revalidation (durable, via the job queue).

A tick (job type `discovery_revalidate_listings`) re-checks the listings
that are due, oldest first, at most `discovery_revalidate_batch` per tick:

  shortlisted by someone            every  6 h
  returned by a search in last 48 h every 24 h
  everything else                   every  7 days
(per-retailer override: policy {"revalidate_hours": {"shortlisted": .., "recent": .., "other": ..}})

For each due listing the retailer's offers endpoint is called (only if the
connector declares `offers`); variant prices/stock are updated and a
price_observation is appended only when something changed. A 404 marks the
listing gone (history kept). Rate limits/timeouts leave it due for the next
tick. The tick then schedules the next tick (`delay_seconds`), so one
bootstrap enqueue keeps it running; a lost tick is re-created by
`ensure_scheduled()` (called at worker start and by the admin CLI).

This is periodic revalidation, not real-time tracking: freshness is bounded
by the intervals above and each listing shows its last_checked_at.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.discovery.connectors import registry as connector_registry
from app.discovery.connectors.base import ConnectorError, ConnectorErrorKind, RawListing, RawVariant, RetailerConfig
from app.discovery.persistence import _record_price_changes, mark_gone, utcnow
from app.models.discovery import Listing, ListingVariant, Retailer
from app.parsers.base import ParsedAvailability
from app.parsers.http import DeadlineExceeded

log = logging.getLogger("shopdeck.discovery.revalidation")
JOB_TYPE = "discovery_revalidate_listings"
DEFAULT_HOURS = {"shortlisted": 6, "recent": 24, "other": 168}

_DUE_SQL = text("""
    SELECT l.id
    FROM listings l
    JOIN retailers r ON r.id = l.retailer_id AND r.status = 'live'
    WHERE l.gone_at IS NULL
      AND coalesce(l.last_checked_at, l.last_fetched_at) < :now - make_interval(hours => CASE
            WHEN EXISTS (SELECT 1 FROM shortlist_items s WHERE s.listing_id = l.id)
                 THEN coalesce((r.policy -> 'revalidate_hours' ->> 'shortlisted')::int, :h_short)
            WHEN EXISTS (SELECT 1 FROM query_cache q WHERE q.retailer_id = r.id AND l.id = ANY(q.listing_ids)
                                                     AND q.fetched_at > :now - interval '48 hours')
                 THEN coalesce((r.policy -> 'revalidate_hours' ->> 'recent')::int, :h_recent)
            ELSE coalesce((r.policy -> 'revalidate_hours' ->> 'other')::int, :h_other) END)
    ORDER BY coalesce(l.last_checked_at, l.last_fetched_at)
    LIMIT :limit
""")


def due_listing_ids(db: Session, *, now: datetime | None = None, limit: int = 50) -> list:
    return list(db.execute(_DUE_SQL, {"now": now or utcnow(), "limit": limit, "h_short": DEFAULT_HOURS["shortlisted"],
                                      "h_recent": DEFAULT_HOURS["recent"], "h_other": DEFAULT_HOURS["other"]}).scalars())


def apply_offers(db: Session, listing: Listing, variants: list[RawVariant], now: datetime) -> int:
    """Update variant/listing price + stock from an offers lookup and append
    price observations for what changed. Returns observations written."""
    existing = {v.source_variant_id: v for v in db.execute(select(ListingVariant).where(ListingVariant.listing_id == listing.id)).scalars()}
    for rv in variants:
        row = existing.get(rv.source_variant_id[:255])
        if row is None:
            row = ListingVariant(listing_id=listing.id, source_variant_id=rv.source_variant_id[:255], title=rv.title, axes={})
            db.add(row)
        row.price, row.currency, row.availability, row.updated_at = rv.price, rv.currency or listing.currency, rv.availability.value, now
    db.flush()
    prices = [v.price for v in variants if v.price is not None]
    if prices:
        listing.price_min, listing.price_max = min(prices), max(prices)
    states = {v.availability for v in variants}
    listing.availability = ("in_stock" if ParsedAvailability.IN_STOCK in states else
                            "out_of_stock" if states == {ParsedAvailability.OUT_OF_STOCK} else listing.availability)
    listing.last_checked_at = now
    shadow = RawListing(source_product_id=listing.source_product_id, title=listing.title, url=listing.url,
                        price_min=listing.price_min, currency=listing.currency,
                        availability=ParsedAvailability(listing.availability), variants=variants)
    return _record_price_changes(db, [(listing.id, shadow)], "revalidate", now)


def _queue_knowledge(db: Session, listing_id, reason: str) -> None:
    from app.knowledge.sync import queue_listing_sync
    from app.services.current_user import get_or_create_default_user
    queue_listing_sync(db, [listing_id], user_id=get_or_create_default_user(db).id, reason=reason)


def run_tick(session_factory, *, limit: int | None = None, build=None, clock=time.monotonic) -> dict:
    settings = get_settings()
    build = build or connector_registry.build
    limit = limit or settings.discovery_revalidate_batch
    stats = {"checked": 0, "changed": 0, "gone": 0, "skipped": 0, "failed": 0}
    with session_factory() as db:
        ids = due_listing_ids(db, limit=limit)
        retailers = {r.id: RetailerConfig.from_row(r) for r in db.execute(select(Retailer)).scalars()}
    connectors: dict = {}
    try:
        for lid in ids:
            with session_factory() as db:
                listing = db.get(Listing, lid)
                if listing is None:
                    continue
                cfg = retailers[listing.retailer_id]
                connector = connectors.get(cfg.key)
                if connector is None:
                    connector = connectors[cfg.key] = build(cfg, timeout=settings.discovery_retailer_timeout_seconds)
                if not connector.capabilities().offers:
                    listing.last_checked_at = utcnow()   # nothing we can check; don't keep it due forever
                    db.commit()
                    stats["skipped"] += 1
                    continue
                ref = RawListing(source_product_id=listing.source_product_id, title=listing.title, url=listing.url,
                                 raw=(listing.raw or {}).get("source"), currency=listing.currency)
                try:
                    variants = connector.get_offers(ref, deadline=clock() + settings.discovery_retailer_timeout_seconds)
                except ConnectorError as exc:
                    if exc.kind is ConnectorErrorKind.NOT_FOUND:
                        mark_gone(db, listing.id)
                        _queue_knowledge(db, listing.id, "gone")
                        db.commit()
                        stats["gone"] += 1
                    else:
                        stats["failed"] += 1
                        if exc.kind is ConnectorErrorKind.RATE_LIMITED:
                            log.info("revalidation paused for %s: %s", cfg.key, exc)
                    continue
                except DeadlineExceeded:
                    stats["failed"] += 1
                    continue
                written = apply_offers(db, listing, variants, utcnow())
                if written:
                    _queue_knowledge(db, listing.id, f"offers:{utcnow():%Y%m%d%H}")
                db.commit()
                stats["checked"] += 1
                stats["changed"] += 1 if written else 0
    finally:
        for c in connectors.values():
            c.close()
    return stats


def ensure_scheduled(db: Session, user_id, *, delay_seconds: float = 0) -> bool:
    """Make sure a tick is pending (idempotent)."""
    from app.jobs import queue
    from app.models.job import Job, JobStatus

    active = db.execute(select(Job.id).where(Job.job_type == JOB_TYPE, Job.status.in_(JobStatus.ACTIVE)).limit(1)).first()
    if active:
        return False
    queue.enqueue(db, job_type=JOB_TYPE, user_id=user_id, payload={}, idempotency_key=f"{JOB_TYPE}:{int(time.time())}",
                  delay_seconds=delay_seconds)
    return True
