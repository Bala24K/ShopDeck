"""
Job handlers. Each takes (lease, session_factory) and either returns a
result dict (the worker then records completion) or returns COMPLETED when
it already recorded completion inside its own transaction.

Every handler must be safe to run more than once (at-least-once delivery).
"""
from __future__ import annotations

from typing import Callable
from uuid import UUID

from sqlalchemy import select

from app.jobs.queue import Lease, PermanentJobError, RetryableJobError
from app.models.job import Job

COMPLETED = object()  # sentinel: handler already committed its own fenced completion


def _blob(session_factory, job_id: UUID) -> bytes:
    with session_factory() as s:
        data = s.execute(select(Job.payload_blob).where(Job.id == job_id)).scalar_one_or_none()
    if data is None:
        raise PermanentJobError("job has no stored payload")
    return bytes(data)


def handle_store_refresh(lease: Lease, session_factory):
    """
    Idempotent by construction (P0.1): a refresh run replaces the catalogue
    state atomically, and a re-delivered job takes over the store claim left
    by its own dead attempt (store_refreshes.job_id). A FAILED refresh is
    retried with backoff (store outages are usually transient); PARTIAL and
    SKIPPED are final outcomes, not errors.
    """
    from app.models.store import RefreshResult
    from app.services import store_service

    store_id = UUID(lease.payload["store_id"])
    with session_factory() as s:
        try:
            run = store_service.refresh_store(s, store_id=store_id, user_id=lease.user_id, job_id=lease.job_id)
        except store_service.StoreNotFoundError as exc:
            raise PermanentJobError("store no longer exists") from exc
        if run is None:  # the store was deleted mid-refresh
            raise PermanentJobError("store was removed during the refresh")
        outcome = {
            "refresh_id": str(run.id),
            "result": run.result.value if run.result else None,
            "products_found": run.products_found,
            "products_updated": run.products_updated,
            "products_deactivated": run.products_deactivated,
            "fetch_complete": run.fetch_complete,
            "error": run.error_message,
        }
        if run.result == RefreshResult.FAILED:
            raise RetryableJobError(run.error_message or "refresh failed")
    return {**outcome, "_resource_id": str(store_id)}


def _ingest(lease: Lease, session_factory, content: bytes):
    from app.services.document_service import ingest_document_for_job

    p = lease.payload
    ingest_document_for_job(
        lease, user_id=lease.user_id, filename=p["filename"], content_bytes=content, title=p.get("title"),
        allowed_roles=p.get("allowed_roles"), extra_metadata=p.get("metadata"), session_factory=session_factory,
    )
    return COMPLETED


def handle_document_ingestion(lease: Lease, session_factory):
    return _ingest(lease, session_factory, _blob(session_factory, lease.job_id))


def handle_alert_email(lease: Lease, session_factory):
    """Transactional-outbox delivery of a back-in-stock email. Enqueued inside
    the catalogue transaction, so it exists only if the restock committed.
    At-least-once: a crash after sending but before completion re-sends."""
    from types import SimpleNamespace

    from app.alerts.email_service import send_back_in_stock_email

    p = lease.payload
    send_back_in_stock_email(to=p["email"], product=SimpleNamespace(name=p["product_name"], original_url=p["product_url"]))
    return {"sent_to": p["email"], "_resource_id": p.get("alert_id")}


def handle_discovery_revalidate_query(lease: Lease, session_factory):
    """Refresh one stale discovery cache page (queued when a search served
    it stale). Idempotent: re-fetching and upserting the same page twice
    leaves the same listings and at most one new price observation per
    actual change. Retailer errors are retried with the queue's backoff."""
    import threading
    import time
    from datetime import datetime
    from decimal import Decimal

    from app.discovery.connectors import registry as connector_registry
    from app.discovery.connectors.base import ConnectorError, ConnectorErrorKind, RetailerConfig, SearchRequest
    from app.discovery.search import DiscoverySearch, RetailerOutcome
    from app.models.discovery import Retailer

    p = lease.payload
    with session_factory() as s:
        row = s.get(Retailer, UUID(p["retailer_id"]))
        if row is None:
            raise PermanentJobError("retailer no longer exists")
        cfg = RetailerConfig.from_row(row)
    if cfg.status != "live":
        return {"skipped": f"retailer is {cfg.status}", "_resource_id": str(cfg.id)}
    r = dict(p["request"])
    for k in ("price_min", "price_max"):
        if r.get(k) is not None:
            r[k] = Decimal(str(r[k]))
    req = SearchRequest(**r)
    searcher = DiscoverySearch(session_factory=session_factory)
    connector = connector_registry.build(cfg, timeout=searcher.settings.discovery_retailer_timeout_seconds)
    outcome = RetailerOutcome(cfg.key, cfg.name)
    deadline = time.monotonic() + searcher.settings.discovery_retailer_timeout_seconds
    from app.discovery.query.schema import StructuredQuery
    sq = StructuredQuery(original=req.keywords or "revalidate", category=req.category, keywords=req.keywords)
    try:
        with session_factory() as s:
            ids, has_more, _ = searcher._live_page(s, connector, cfg, sq, req, p["query_hash"], req.page, deadline, threading.Event(), outcome)
    except ConnectorError as exc:
        if exc.kind in (ConnectorErrorKind.AUTH, ConnectorErrorKind.BLOCKED, ConnectorErrorKind.NOT_SUPPORTED):
            raise PermanentJobError(str(exc)) from exc
        raise RetryableJobError(str(exc)) from exc
    finally:
        connector.close()
    return {"listings": len(ids), "has_more": has_more, "issues": outcome.issues[:5], "_resource_id": str(cfg.id)}


def handle_discovery_revalidate_listings(lease: Lease, session_factory):
    """One revalidation tick, then schedule the next one. Idempotent: a
    re-delivered tick re-checks whatever is still due; price observations
    are only written on change."""
    from app.config import get_settings
    from app.discovery import revalidation
    from app.jobs import queue

    stats = revalidation.run_tick(session_factory)
    delay = get_settings().discovery_revalidate_interval_seconds
    with session_factory() as s:
        queue.enqueue(s, job_type=revalidation.JOB_TYPE, user_id=lease.user_id, payload={},
                      idempotency_key=f"{revalidation.JOB_TYPE}:after:{lease.job_id}", delay_seconds=delay)
    return {**stats, "next_tick_in_seconds": delay}


def handle_discovery_fetch_reviews(lease: Lease, session_factory):
    """Fetch a listing's permitted reviews, flag duplicates/bursts and
    rebuild its theme evidence. Idempotent (upsert by source review id)."""
    import time

    from app.discovery import reviews
    from app.discovery.connectors import registry as connector_registry
    from app.discovery.connectors.base import ConnectorError, ConnectorErrorKind, RawListing, RetailerConfig
    from app.models.discovery import Listing, Retailer

    with session_factory() as s:
        listing = s.get(Listing, UUID(lease.payload["listing_id"]))
        if listing is None:
            raise PermanentJobError("listing no longer exists")
        cfg = RetailerConfig.from_row(s.get(Retailer, listing.retailer_id))
        ref = RawListing(source_product_id=listing.source_product_id, title=listing.title, url=listing.url,
                         raw=(listing.raw or {}).get("source"))
    connector = connector_registry.build(cfg)
    try:
        if not connector.capabilities().reviews:
            return {"skipped": "retailer provides no reviews", "_resource_id": lease.payload["listing_id"]}
        try:
            raw_reviews = connector.get_reviews(ref, deadline=time.monotonic() + 15)
        except ConnectorError as exc:
            if exc.kind in (ConnectorErrorKind.NOT_FOUND, ConnectorErrorKind.NOT_SUPPORTED, ConnectorErrorKind.BLOCKED):
                raise PermanentJobError(str(exc)) from exc
            raise RetryableJobError(str(exc)) from exc
    finally:
        connector.close()
    with session_factory() as s:
        listing = s.get(Listing, UUID(lease.payload["listing_id"]))
        ids = reviews.ingest_reviews(s, listing, raw_reviews)
        mentions = reviews.extract_themes(s, listing)
        reviews.mark_reviews_fetched(s, listing.id)
        if ids or mentions:
            from app.knowledge.sync import queue_listing_sync
            queue_listing_sync(s, [listing.id], user_id=lease.user_id, reason=f"reviews:{lease.job_id}")
        s.commit()
    return {"reviews": len(ids), "theme_mentions": mentions, "_resource_id": lease.payload["listing_id"]}


def handle_discovery_match_listings(lease: Lease, session_factory):
    """Entity resolution for listings a search just stored. Idempotent
    (decisions are upserts; people's corrections are never overridden). A
    deadlock with a concurrent matcher is retried in a fresh transaction."""
    from sqlalchemy.exc import OperationalError

    from app.discovery.matching import match_listings

    ids = [UUID(i) for i in lease.payload.get("listing_ids", [])]
    for attempt in range(3):
        with session_factory() as s:
            try:
                stats = match_listings(s, ids)
                s.commit()
                return {**stats, "listings": len(ids)}
            except OperationalError as exc:
                s.rollback()
                if "deadlock" not in str(exc).lower() or attempt == 2:
                    raise RetryableJobError(f"matching failed: {type(exc.orig).__name__ if exc.orig else exc}") from exc


def handle_knowledge_sync_store(lease: Lease, session_factory):
    """Turn a store's catalogue into product knowledge documents after a
    refresh commits (enqueued inside the catalogue transaction). Idempotent:
    unchanged products are skipped by content hash."""
    from app.knowledge.sync import sync_store_documents
    from app.models.store import Store

    store_id = UUID(lease.payload["store_id"])
    with session_factory() as s:
        if s.get(Store, store_id) is None:
            return {"skipped": "store no longer exists", "_resource_id": str(store_id)}
        stats = sync_store_documents(s, store_id)
    if stats.embedding_failed:
        raise RetryableJobError(f"embedding failed for {stats.embedding_failed} documents; chunks stored without vectors")
    return {**stats.to_dict(), "_resource_id": str(store_id)}


def handle_knowledge_sync_listings(lease: Lease, session_factory):
    """Turn discovery listings (with specs, variants, reviews and review
    themes) into shared product knowledge documents. Idempotent."""
    from app.knowledge.sync import sync_listing_documents

    ids = [UUID(i) for i in lease.payload.get("listing_ids", [])]
    with session_factory() as s:
        stats = sync_listing_documents(s, ids)
    if stats.embedding_failed:
        raise RetryableJobError(f"embedding failed for {stats.embedding_failed} documents; chunks stored without vectors")
    return {**stats.to_dict(), "listings": len(ids)}


HANDLERS: dict[str, Callable] = {
    "knowledge_sync_store": handle_knowledge_sync_store,
    "knowledge_sync_listings": handle_knowledge_sync_listings,
    "discovery_match_listings": handle_discovery_match_listings,
    "discovery_fetch_reviews": handle_discovery_fetch_reviews,
    "discovery_revalidate_query": handle_discovery_revalidate_query,
    "discovery_revalidate_listings": handle_discovery_revalidate_listings,
    "store_refresh": handle_store_refresh,
    "document_ingestion": handle_document_ingestion,
    "text_ingestion": handle_document_ingestion,  # same handler; text is stored as UTF-8 bytes
    "alert_email": handle_alert_email,
}

__all__ = ["HANDLERS", "COMPLETED"]
