"""durable PostgreSQL job queue

Revision ID: c9e2f4a7b1d3
Revises: b5d1c3a8e2f0
Create Date: 2026-11-12

Turns `jobs` (previously a progress record for in-process BackgroundTasks)
into a durable queue claimed by worker processes with
SELECT ... FOR UPDATE SKIP LOCKED.

States: pending -> processing -> completed | failed (permanent error) | dead (retries exhausted)
A retryable failure goes back to pending with run_after in the future.

Existing rows: old 'pending'/'processing' jobs belonged to BackgroundTasks
that no longer exist (they never survive a restart), so they are marked
'failed' with an explanatory error instead of being silently picked up by a
worker without the payload they need.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "c9e2f4a7b1d3"
down_revision: Union[str, Sequence[str], None] = "b5d1c3a8e2f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("jobs", sa.Column("payload_blob", sa.LargeBinary(), nullable=True))
    op.add_column("jobs", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("jobs", sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"))
    # naive UTC, like every other timestamp column in this schema
    op.add_column("jobs", sa.Column("run_after", sa.DateTime(), nullable=False, server_default=sa.text("timezone('utc', now())")))
    op.add_column("jobs", sa.Column("locked_by", sa.String(length=255), nullable=True))
    op.add_column("jobs", sa.Column("locked_at", sa.DateTime(), nullable=True))
    op.add_column("jobs", sa.Column("lease_expires_at", sa.DateTime(), nullable=True))
    op.add_column("jobs", sa.Column("last_error", sa.Text(), nullable=True))
    op.add_column("jobs", sa.Column("idempotency_key", sa.String(length=255), nullable=True))
    op.add_column("jobs", sa.Column("started_at", sa.DateTime(), nullable=True))
    op.add_column("jobs", sa.Column("finished_at", sa.DateTime(), nullable=True))

    op.execute(
        "UPDATE jobs SET status = 'failed', finished_at = now(), "
        "error_message = coalesce(error_message, 'Abandoned: created by the pre-queue in-process runner, which does not survive restarts'), "
        "last_error = coalesce(error_message, 'Abandoned: created by the pre-queue in-process runner, which does not survive restarts') "
        "WHERE status IN ('pending', 'processing')"
    )

    # Idempotency: at most one *active* job per key. Finished jobs don't block resubmission.
    op.create_index(
        "uq_jobs_active_idempotency_key", "jobs", ["idempotency_key"], unique=True,
        postgresql_where=sa.text("status IN ('pending', 'processing') AND idempotency_key IS NOT NULL"),
    )
    # Claim path: due pending jobs, and processing jobs whose lease may have expired.
    op.create_index("ix_jobs_pending_run_after", "jobs", ["run_after"], postgresql_where=sa.text("status = 'pending'"))
    op.create_index("ix_jobs_processing_lease", "jobs", ["lease_expires_at"], postgresql_where=sa.text("status = 'processing'"))
    op.create_index("ix_jobs_status_created", "jobs", ["status", "created_at"])
    op.create_index("ix_jobs_user_updated", "jobs", ["user_id", "updated_at"])  # SSE change feed

    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", sa.String(length=255), primary_key=True),
        sa.Column("hostname", sa.String(length=255), nullable=False),
        sa.Column("pid", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("current_job_id", sa.UUID(), nullable=True),
        sa.Column("jobs_processed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("jobs_failed", sa.Integer(), nullable=False, server_default="0"),
    )

    # Which job started a refresh run: lets a re-delivered job take over the
    # store claim left behind by its own earlier (dead) attempt.
    op.add_column("store_refreshes", sa.Column("job_id", sa.UUID(), nullable=True))


def downgrade() -> None:
    op.drop_column("store_refreshes", "job_id")
    op.drop_table("worker_heartbeats")
    op.drop_index("ix_jobs_user_updated", table_name="jobs")
    op.drop_index("ix_jobs_status_created", table_name="jobs")
    op.drop_index("ix_jobs_processing_lease", table_name="jobs")
    op.drop_index("ix_jobs_pending_run_after", table_name="jobs")
    op.drop_index("uq_jobs_active_idempotency_key", table_name="jobs")
    for col in ("finished_at", "started_at", "idempotency_key", "last_error", "lease_expires_at", "locked_at",
                "locked_by", "run_after", "max_attempts", "attempts", "payload_blob", "payload"):
        op.drop_column("jobs", col)
