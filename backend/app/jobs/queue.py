"""
Durable PostgreSQL job queue.

Delivery semantics: AT-LEAST-ONCE. A job can run more than once — a worker
may die after doing the work but before recording completion, or lose its
lease while still running. Handlers are therefore written to be safe to
repeat, and every state transition a worker makes is *fenced*: it only
applies if the worker still holds the lease for that exact attempt
(`locked_by` + `attempts`). A worker that lost its lease can't complete,
fail or reschedule a job that another worker has since claimed.

Claiming uses SELECT ... FOR UPDATE SKIP LOCKED, so concurrent workers never
block on, or double-claim, the same row.

All timestamps are naive UTC, taken from the database clock
(`timezone('utc', now())`) so that workers on different hosts agree.
"""
from __future__ import annotations

import os
import random
import socket
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.job import Job, JobStatus, WorkerHeartbeat

settings = get_settings()

DB_NOW = text("timezone('utc', now())")
_ACTIVE_KEY_PREDICATE = text("status IN ('pending', 'processing') AND idempotency_key IS NOT NULL")
_MAX_ERROR_CHARS = 2000


class PermanentJobError(Exception):
    """The job can never succeed as submitted (bad input, unsupported file,
    deleted resource). Not retried; ends in status 'failed'."""


class RetryableJobError(Exception):
    """Transient failure; retried with backoff until max_attempts."""


class LeaseLost(Exception):
    """This worker no longer holds the job's lease; it must stop and write nothing."""


@dataclass(frozen=True)
class Lease:
    job_id: UUID
    job_type: str
    user_id: UUID
    worker_id: str
    attempt: int
    max_attempts: int
    payload: dict


def new_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def backoff_seconds(attempt: int, *, rng: random.Random | None = None) -> float:
    """Exponential backoff with "equal jitter": half the exponential delay is
    fixed, half is random. Spreads out retries of jobs that failed together
    (e.g. one store outage) while guaranteeing a minimum gap, which full
    jitter (uniform(0, d)) doesn't."""
    rng = rng or random
    ceiling = min(settings.job_backoff_cap_seconds, settings.job_backoff_base_seconds * (2 ** max(attempt - 1, 0)))
    return ceiling / 2 + rng.uniform(0, ceiling / 2)


def _clip(message: str) -> str:
    return message if len(message) <= _MAX_ERROR_CHARS else message[: _MAX_ERROR_CHARS - 1] + "…"


# --------------------------------------------------------------- enqueue

def enqueue(
    session: Session,
    *,
    job_type: str,
    user_id: UUID,
    payload: dict | None = None,
    payload_blob: bytes | None = None,
    idempotency_key: str | None = None,
    resource_id: str | None = None,
    max_attempts: int | None = None,
    commit: bool = True,
    delay_seconds: float | None = None,
) -> tuple[Job, bool]:
    """
    Insert a pending job. With an idempotency_key, at most one *active*
    (pending/processing) job exists per key: a duplicate submission returns
    the existing active job and created=False. Once that job finishes, the
    same key can be submitted again (e.g. the next refresh of a store).

    `commit=False` lets a caller enqueue inside its own transaction — the
    transactional-outbox pattern used for back-in-stock emails.

    `delay_seconds` schedules the job for later (run_after = now + delay),
    computed on the database clock like every other queue timestamp.
    """
    run_after = DB_NOW if not delay_seconds else func.timezone("utc", func.now()) + timedelta(seconds=float(delay_seconds))
    for _ in range(3):  # tolerate the active job finishing between INSERT and SELECT
        stmt = pg_insert(Job).values(
            id=uuid.uuid4(),
            user_id=user_id,
            job_type=job_type,
            status=JobStatus.PENDING,
            progress=0,
            resource_id=resource_id,
            payload=payload or {},
            payload_blob=payload_blob,
            attempts=0,
            max_attempts=max_attempts or settings.job_default_max_attempts,
            run_after=run_after,
            idempotency_key=idempotency_key,
            created_at=DB_NOW,
            updated_at=DB_NOW,
        )
        if idempotency_key:
            stmt = stmt.on_conflict_do_nothing(index_elements=["idempotency_key"], index_where=_ACTIVE_KEY_PREDICATE)
        new_id = session.execute(stmt.returning(Job.id)).scalar_one_or_none()
        if new_id is not None:
            if commit:
                session.commit()
            return session.get(Job, new_id), True
        existing = session.execute(
            select(Job).where(Job.idempotency_key == idempotency_key, Job.status.in_(JobStatus.ACTIVE))
        ).scalar_one_or_none()
        if existing is not None:
            if commit:
                session.commit()
            return existing, False
    raise RuntimeError(f"Could not enqueue job with idempotency key {idempotency_key!r}")


# --------------------------------------------------------------- claim / lease

_CLAIM_SQL = text("""
WITH next AS (
    SELECT id FROM jobs
    WHERE (status = 'pending' AND run_after <= timezone('utc', now()))
       OR (status = 'processing' AND lease_expires_at < timezone('utc', now()) AND attempts < max_attempts)
    ORDER BY run_after, created_at
    FOR UPDATE SKIP LOCKED
    LIMIT 1
)
UPDATE jobs AS j SET
    last_error = CASE WHEN j.status = 'processing'
                      THEN 'Previous attempt lost its lease (worker presumed dead); job was reclaimed'
                      ELSE j.last_error END,
    status = 'processing',
    attempts = j.attempts + 1,
    locked_by = :worker_id,
    locked_at = timezone('utc', now()),
    lease_expires_at = timezone('utc', now()) + make_interval(secs => :lease_seconds),
    started_at = coalesce(j.started_at, timezone('utc', now())),
    updated_at = timezone('utc', now())
FROM next
WHERE j.id = next.id
RETURNING j.id, j.job_type, j.user_id, j.attempts, j.max_attempts, j.payload
""")

_REAP_SQL = text("""
UPDATE jobs SET
    status = 'dead',
    error_message = 'Lease expired on the final attempt (worker presumed dead)',
    last_error = 'Lease expired on the final attempt (worker presumed dead)',
    locked_by = NULL, lease_expires_at = NULL,
    finished_at = timezone('utc', now()), updated_at = timezone('utc', now())
WHERE status = 'processing' AND lease_expires_at < timezone('utc', now()) AND attempts >= max_attempts
""")


def reap_expired(session: Session) -> int:
    """Dead-letter jobs whose lease expired on their final attempt. (Expired
    leases with attempts left are simply reclaimable by `claim`.)"""
    count = session.execute(_REAP_SQL).rowcount
    session.commit()
    return count


def claim(session: Session, worker_id: str, *, lease_seconds: int | None = None) -> Lease | None:
    row = session.execute(
        _CLAIM_SQL, {"worker_id": worker_id, "lease_seconds": lease_seconds or settings.job_lease_seconds}
    ).one_or_none()
    session.commit()
    if row is None:
        return None
    return Lease(job_id=row.id, job_type=row.job_type, user_id=row.user_id, worker_id=worker_id,
                 attempt=row.attempts, max_attempts=row.max_attempts, payload=row.payload or {})


def _fenced(lease: Lease):
    return (
        Job.id == lease.job_id,
        Job.status == JobStatus.PROCESSING,
        Job.locked_by == lease.worker_id,
        Job.attempts == lease.attempt,
    )


def renew(session: Session, lease: Lease, *, lease_seconds: int | None = None) -> bool:
    secs = lease_seconds or settings.job_lease_seconds
    result = session.execute(
        update(Job).where(*_fenced(lease)).values(
            lease_expires_at=text(f"timezone('utc', now()) + interval '{int(secs)} seconds'"),
            updated_at=DB_NOW,
        ).execution_options(synchronize_session=False)
    )
    session.commit()
    return result.rowcount == 1


def set_progress(session: Session, lease: Lease, progress: int) -> None:
    result = session.execute(
        update(Job).where(*_fenced(lease)).values(progress=max(0, min(100, progress)), updated_at=DB_NOW)
        .execution_options(synchronize_session=False)
    )
    session.commit()
    if result.rowcount == 0:
        raise LeaseLost(f"job {lease.job_id}: lease lost")


def complete(session: Session, lease: Lease, *, result: dict | None = None, resource_id: str | None = None) -> None:
    """Mark completed — WITHOUT committing, so a handler can make this part
    of the same transaction as its own writes (then the work and the
    completion become visible together, or not at all). Raises LeaseLost if
    the lease is gone; the caller must roll back."""
    values = dict(status=JobStatus.COMPLETED, progress=100, result_json=result, locked_by=None,
                  lease_expires_at=None, finished_at=DB_NOW, updated_at=DB_NOW, error_message=None)
    if resource_id is not None:
        values["resource_id"] = resource_id
    outcome = session.execute(update(Job).where(*_fenced(lease)).values(**values).execution_options(synchronize_session=False))
    if outcome.rowcount == 0:
        raise LeaseLost(f"job {lease.job_id}: lease lost before completion")


def fail(session: Session, lease: Lease, error: BaseException | str, *, permanent: bool, rng: random.Random | None = None) -> str:
    """Record a failed attempt: permanent -> 'failed'; retries exhausted ->
    'dead'; otherwise back to 'pending' after backoff. Returns the new status
    ('' if the lease was already lost, in which case nothing is written)."""
    message = _clip(str(error) or type(error).__name__ if isinstance(error, BaseException) else str(error))
    session.rollback()
    if permanent:
        values = dict(status=JobStatus.FAILED, error_message=message, last_error=message, finished_at=DB_NOW)
    elif lease.attempt >= lease.max_attempts:
        values = dict(status=JobStatus.DEAD, error_message=f"Retries exhausted after {lease.attempt} attempts: {message}",
                      last_error=message, finished_at=DB_NOW)
    else:
        delay = backoff_seconds(lease.attempt, rng=rng)
        values = dict(status=JobStatus.PENDING, last_error=message,
                      run_after=text(f"timezone('utc', now()) + interval '{delay:.3f} seconds'"))
    values.update(locked_by=None, lease_expires_at=None, updated_at=DB_NOW)
    outcome = session.execute(update(Job).where(*_fenced(lease)).values(**values).execution_options(synchronize_session=False))
    session.commit()
    return values["status"] if outcome.rowcount else ""


def manual_retry(session: Session, job_id: UUID) -> Job | None:
    """Operator action: put a failed/dead job back in the queue with a fresh
    attempt budget. Returns None if the job isn't in a retryable state.
    Raises IntegrityError if another active job already holds the same
    idempotency key (the caller should report a conflict)."""
    outcome = session.execute(
        update(Job).where(Job.id == job_id, Job.status.in_(JobStatus.RETRYABLE_BY_HAND)).values(
            status=JobStatus.PENDING, attempts=0, run_after=DB_NOW, progress=0, error_message=None,
            finished_at=None, locked_by=None, lease_expires_at=None, updated_at=DB_NOW,
        ).execution_options(synchronize_session=False)
    )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise
    if outcome.rowcount == 0:
        return None
    session.expire_all()
    return session.get(Job, job_id)


# --------------------------------------------------------------- heartbeat / status

def heartbeat(session: Session, worker_id: str, *, started_at: datetime, current_job_id: UUID | None,
              processed: int, failed: int) -> None:
    host, pid, _ = worker_id.split(":", 2)
    stmt = pg_insert(WorkerHeartbeat).values(
        worker_id=worker_id, hostname=host, pid=int(pid), started_at=started_at, last_seen_at=DB_NOW,
        current_job_id=current_job_id, jobs_processed=processed, jobs_failed=failed,
    )
    stmt = stmt.on_conflict_do_update(index_elements=["worker_id"], set_={
        "last_seen_at": DB_NOW, "current_job_id": current_job_id, "jobs_processed": processed, "jobs_failed": failed,
    })
    session.execute(stmt)
    session.commit()


def remove_heartbeat(session: Session, worker_id: str) -> None:
    session.execute(text("DELETE FROM worker_heartbeats WHERE worker_id = :w"), {"w": worker_id})
    session.commit()


def queue_status(session: Session) -> dict:
    now = session.execute(select(DB_NOW)).scalar_one()
    by_status = dict(session.execute(select(Job.status, func.count()).group_by(Job.status)).all())
    by_type = [
        {"job_type": t, "status": s, "count": c}
        for t, s, c in session.execute(select(Job.job_type, Job.status, func.count()).group_by(Job.job_type, Job.status)).all()
    ]
    oldest_due = session.execute(
        select(func.min(Job.run_after)).where(Job.status == JobStatus.PENDING, Job.run_after <= now)
    ).scalar_one()
    expired_leases = session.execute(
        select(func.count()).select_from(Job).where(Job.status == JobStatus.PROCESSING, Job.lease_expires_at < now)
    ).scalar_one()
    alive_after = now - timedelta(seconds=settings.worker_heartbeat_seconds * 3)
    workers = [
        {
            "worker_id": w.worker_id, "hostname": w.hostname, "pid": w.pid,
            "started_at": w.started_at.isoformat(), "last_seen_at": w.last_seen_at.isoformat(),
            "alive": w.last_seen_at >= alive_after,
            "current_job_id": str(w.current_job_id) if w.current_job_id else None,
            "jobs_processed": w.jobs_processed, "jobs_failed": w.jobs_failed,
        }
        for w in session.execute(select(WorkerHeartbeat).order_by(WorkerHeartbeat.started_at)).scalars()
    ]
    return {
        "now": now.isoformat(),
        "counts": {s: by_status.get(s, 0) for s in (JobStatus.PENDING, JobStatus.PROCESSING, JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.DEAD)},
        "by_type": by_type,
        "oldest_due_pending_age_seconds": (now - oldest_due).total_seconds() if oldest_due else 0.0,
        "expired_leases": expired_leases,
        "workers": workers,
        "workers_alive": sum(1 for w in workers if w["alive"]),
    }
