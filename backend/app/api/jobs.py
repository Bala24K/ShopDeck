"""
Job queue API: list / inspect jobs, queue health, and manual retry of
failed or dead-lettered jobs.
"""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.jobs import queue
from app.models.job import Job, JobStatus
from app.models.user import User
from app.security.auth import get_current_user_optional

router = APIRouter(prefix="/jobs", tags=["jobs"])


def _is_admin(user: User) -> bool:
    return (getattr(user, "role", "user") or "user") == "admin"


def serialize_job(job: Job) -> dict:
    duration = None
    if job.started_at and job.finished_at:
        duration = (job.finished_at - job.started_at).total_seconds()
    return {
        "id": str(job.id),
        "job_type": job.job_type,
        "status": job.status,
        "progress": job.progress,
        "resource_id": job.resource_id,
        "result": job.result_json,
        "error": job.error_message,
        "last_error": job.last_error,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "run_after": job.run_after.isoformat() if job.run_after else None,
        "locked_by": job.locked_by,
        "lease_expires_at": job.lease_expires_at.isoformat() if job.lease_expires_at else None,
        "created_at": job.created_at.isoformat(),
        "updated_at": job.updated_at.isoformat(),
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "duration_seconds": duration,
    }


@router.get("")
def list_jobs(
    status: str | None = Query(None),
    job_type: str | None = Query(None),
    resource_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None, description="opaque cursor from the previous page's next_cursor"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """Newest first, keyset-paginated on (created_at, id)."""
    stmt = select(Job)
    if not _is_admin(current_user):
        stmt = stmt.where(Job.user_id == current_user.id)
    if status:
        stmt = stmt.where(Job.status == status)
    if job_type:
        stmt = stmt.where(Job.job_type == job_type)
    if resource_id:
        stmt = stmt.where(Job.resource_id == resource_id)
    if cursor:
        try:
            ts_raw, id_raw = cursor.split("|", 1)
            ts, cid = datetime.fromisoformat(ts_raw), UUID(id_raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid cursor") from exc
        stmt = stmt.where(or_(Job.created_at < ts, and_(Job.created_at == ts, Job.id < cid)))
    rows = db.execute(stmt.order_by(Job.created_at.desc(), Job.id.desc()).limit(limit + 1)).scalars().all()
    page, has_more = rows[:limit], len(rows) > limit
    next_cursor = f"{page[-1].created_at.isoformat()}|{page[-1].id}" if has_more and page else None
    return {"items": [serialize_job(j) for j in page], "next_cursor": next_cursor}


@router.get("/queue/status")
def get_queue_status(db: Session = Depends(get_db), current_user: User = Depends(get_current_user_optional)):
    """Queue depth by state and type, age of the oldest due job, expired
    leases, and worker heartbeats. Aggregate counts only — no payloads."""
    return queue.queue_status(db)


@router.get("/{job_id}")
def get_job_status(
    job_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """Polls the progress and completion status of a background job."""
    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if not _is_admin(current_user) and job.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Permission denied to access this job")
    return serialize_job(job)


@router.post("/{job_id}/retry")
def retry_job(
    job_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """Manually re-queue a 'failed' or 'dead' job with a fresh attempt budget."""
    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if not _is_admin(current_user) and job.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Permission denied to retry this job")
    if job.status not in JobStatus.RETRYABLE_BY_HAND:
        raise HTTPException(status_code=409, detail=f"Only failed or dead jobs can be retried (status is {job.status!r})")
    try:
        retried = queue.manual_retry(db, job_id)
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="An equivalent job is already queued or running") from exc
    if retried is None:
        raise HTTPException(status_code=409, detail="Job changed state before it could be retried")
    return serialize_job(retried)
