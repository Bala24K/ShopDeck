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


HANDLERS: dict[str, Callable] = {
    "store_refresh": handle_store_refresh,
    "document_ingestion": handle_document_ingestion,
    "text_ingestion": handle_document_ingestion,  # same handler; text is stored as UTF-8 bytes
    "alert_email": handle_alert_email,
}

__all__ = ["HANDLERS", "COMPLETED"]
