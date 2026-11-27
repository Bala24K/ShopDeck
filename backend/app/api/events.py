"""
Server-Sent Events for live job and store-refresh progress.

GET /events/stream emits:
  event: job    a job of this user changed (full job JSON)
  event: store  a store of this user changed status/progress
  event: queue  queue counts + live workers (every ~5 s)
plus a comment heartbeat every 15 s so proxies keep the connection open.

Design notes
* Change detection polls `updated_at`/`last_refresh_started_at` once per
  second with a short-lived session per tick. An open stream therefore never
  holds a DB connection, unlike LISTEN/NOTIFY, which needs a dedicated
  connection per client (or a separate fan-out process).
* Event ids are database timestamps. EventSource reconnects automatically and
  sends Last-Event-ID, from which the stream resumes without gaps.
* Streams close after STREAM_SECONDS; the client simply reconnects. This
  bounds the lifetime of any one request.
* EventSource can't send an Authorization header, so a bearer token may be
  passed as ?access_token=... (only over HTTPS in production).
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy import or_, select

from app.api.jobs import serialize_job
from app.database.session import SessionLocal
from app.jobs import queue
from app.models.job import Job
from app.models.store import Store
from app.models.user import User
from app.services.current_user import get_or_create_default_user

router = APIRouter(prefix="/events", tags=["events"])

POLL_SECONDS = 1.0
QUEUE_EVERY_TICKS = 5
HEARTBEAT_EVERY_TICKS = 15
STREAM_SECONDS = 300


def _resolve_user_id(access_token: str | None) -> UUID:
    from app.config import get_settings
    from app.security.auth import decode_access_token

    with SessionLocal() as s:
        if access_token:
            payload = decode_access_token(access_token)
            user = s.get(User, UUID(payload["sub"])) if payload.get("sub") else None
            if user is None:
                raise HTTPException(status_code=401, detail="Invalid token")
            return user.id
        from app.security.startup import auth_enforced
        if auth_enforced(get_settings()):
            raise HTTPException(status_code=401, detail="Authentication token required")
        return get_or_create_default_user(s).id


def _store_event(store: Store) -> dict:
    return {
        "id": str(store.id), "name": store.name, "status": store.status.value if hasattr(store.status, "value") else store.status,
        "status_detail": store.status_detail, "product_count": store.product_count,
        "last_refresh_started_at": store.last_refresh_started_at.isoformat() if store.last_refresh_started_at else None,
        "last_refresh_succeeded_at": store.last_refresh_succeeded_at.isoformat() if store.last_refresh_succeeded_at else None,
    }


def _poll(user_id: UUID, since: datetime, store_state: dict, include_queue: bool):
    """One tick: changed jobs since `since`, stores whose visible state changed."""
    with SessionLocal() as s:
        now = s.execute(select(queue.DB_NOW)).scalar_one()
        jobs = s.execute(
            select(Job).where(Job.user_id == user_id, Job.updated_at > since).order_by(Job.updated_at).limit(200)
        ).scalars().all()
        stores = s.execute(select(Store).where(Store.user_id == user_id)).scalars().all()
        changed_stores = []
        for store in stores:
            event = _store_event(store)
            fingerprint = (event["status"], event["status_detail"], event["product_count"], event["last_refresh_started_at"])
            if store_state.get(event["id"]) != fingerprint:
                store_state[event["id"]] = fingerprint
                changed_stores.append(event)
        queue_payload = None
        if include_queue:
            status = queue.queue_status(s)
            queue_payload = {"counts": status["counts"], "workers_alive": status["workers_alive"],
                             "oldest_due_pending_age_seconds": status["oldest_due_pending_age_seconds"]}
        return now, [serialize_job(j) for j in jobs], changed_stores, queue_payload


def _format(event: str, data, event_id: str | None = None) -> str:
    lines = [f"event: {event}"]
    if event_id:
        lines.append(f"id: {event_id}")
    lines.append("data: " + json.dumps(data, default=str))
    return "\n".join(lines) + "\n\n"


@router.get("/stream")
async def stream(
    request: Request,
    access_token: str | None = Query(None),
    last_event_id: str | None = Query(None, alias="lastEventId"),
):
    user_id = await run_in_threadpool(_resolve_user_id, access_token)
    resume_from = request.headers.get("last-event-id") or last_event_id
    try:
        since = datetime.fromisoformat(resume_from) if resume_from else None
    except ValueError:
        since = None

    async def generate():
        nonlocal since
        if since is None:
            with SessionLocal() as s:
                since = s.execute(select(queue.DB_NOW)).scalar_one() - timedelta(seconds=5)
        store_state: dict = {}
        yield "retry: 3000\n\n"
        ticks = 0
        deadline = asyncio.get_running_loop().time() + STREAM_SECONDS
        while asyncio.get_running_loop().time() < deadline:
            if await request.is_disconnected():
                return
            include_queue = ticks % QUEUE_EVERY_TICKS == 0
            now, jobs, stores, queue_payload = await run_in_threadpool(_poll, user_id, since, store_state, include_queue)
            event_id = now.isoformat()
            for job in jobs:
                yield _format("job", job, event_id)
            for store in stores:
                yield _format("store", store, event_id)
            if queue_payload is not None:
                yield _format("queue", queue_payload, event_id)
            if jobs:
                since = max(datetime.fromisoformat(j["updated_at"]) for j in jobs)
            if ticks % HEARTBEAT_EVERY_TICKS == 0:
                yield ": heartbeat\n\n"
            ticks += 1
            await asyncio.sleep(POLL_SECONDS)

    return StreamingResponse(generate(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive",
    })
