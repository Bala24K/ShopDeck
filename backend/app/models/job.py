import uuid
from datetime import datetime

from sqlalchemy import Column, String, DateTime, ForeignKey, Integer, Text, LargeBinary
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship, deferred

from app.database.session import Base


class JobStatus:
    PENDING = "pending"        # waiting for run_after; also where retryable failures return
    PROCESSING = "processing"  # claimed by a worker holding a lease
    COMPLETED = "completed"
    FAILED = "failed"          # permanent error: will not be retried automatically
    DEAD = "dead"              # dead-letter: retries exhausted (or lease lost on the final attempt)

    ACTIVE = (PENDING, PROCESSING)
    TERMINAL = (COMPLETED, FAILED, DEAD)
    RETRYABLE_BY_HAND = (FAILED, DEAD)


class Job(Base):
    """
    A unit of background work in the durable PostgreSQL queue (see app/jobs/).
    Delivery is at-least-once: a job may run more than once (worker crash,
    lease expiry), so every handler must be safe to repeat.
    """
    __tablename__ = "jobs"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)

    job_type = Column(String(50), nullable=False)  # store_refresh, document_ingestion, text_ingestion, alert_email
    status = Column(String(50), nullable=False, default=JobStatus.PENDING)
    progress = Column(Integer, nullable=False, default=0)  # 0 to 100 percentage
    resource_id = Column(String(255), nullable=True)  # e.g. document_id / store_id

    payload = Column(JSONB, nullable=True)
    # Uploaded file bytes for document ingestion, so a worker in another
    # process can read them. Deferred: never loaded unless accessed.
    payload_blob = deferred(Column(LargeBinary, nullable=True))

    attempts = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=5)
    run_after = Column(DateTime, nullable=False, default=datetime.utcnow)
    locked_by = Column(String(255), nullable=True)
    locked_at = Column(DateTime, nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
    idempotency_key = Column(String(255), nullable=True)

    result_json = Column(JSONB, nullable=True)
    error_message = Column(Text, nullable=True)  # user-facing terminal error (kept for API compatibility)
    last_error = Column(Text, nullable=True)     # most recent attempt's error, including retried ones

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)

    user = relationship("User", back_populates="jobs")


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"

    worker_id = Column(String(255), primary_key=True)
    hostname = Column(String(255), nullable=False)
    pid = Column(Integer, nullable=False)
    started_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_seen_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    current_job_id = Column(UUID(as_uuid=True), nullable=True)
    jobs_processed = Column(Integer, nullable=False, default=0)
    jobs_failed = Column(Integer, nullable=False, default=0)
