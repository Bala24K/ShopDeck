"""
Automated tests for async document processing and background job status tracking.
"""
import uuid
import pytest
from app.database.session import SessionLocal
from app.models.user import User
from app.models.job import Job
from app.models.document import Document
from app.services.document_service import process_document_job_in_background

pytestmark = pytest.mark.db  # isolated test DB only; see tests/conftest.py


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def job_user(db_session):
    user = User(email=f"job-{uuid.uuid4()}@shopdeck.local")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    yield user
    db_session.delete(db_session.get(User, user.id))
    db_session.commit()


def test_async_job_successful_processing(db_session, job_user):
    job = Job(
        user_id=job_user.id,
        job_type="document_ingestion",
        status="pending",
        progress=0,
    )
    db_session.add(job)
    db_session.commit()
    db_session.refresh(job)

    content = "High throughput async ingestion pipelines decouple parsing and embedding from API request threads."
    process_document_job_in_background(
        job_id=job.id,
        user_id=job_user.id,
        filename="async_doc.txt",
        content_bytes=content.encode("utf-8"),
        title="Async Pipeline Guide",
    )

    db_session.refresh(job)
    assert job.status == "completed"
    assert job.progress == 100
    assert job.result_json is not None
    assert job.resource_id is not None

    # Check created document
    doc = db_session.get(Document, uuid.UUID(job.resource_id))
    assert doc is not None
    assert doc.status == "ready"
    assert len(doc.chunks) >= 1


def test_async_job_failure_handling(db_session, job_user):
    job = Job(
        user_id=job_user.id,
        job_type="document_ingestion",
        status="pending",
        progress=0,
    )
    db_session.add(job)
    db_session.commit()
    db_session.refresh(job)

    # Pass unsupported extension to trigger error
    process_document_job_in_background(
        job_id=job.id,
        user_id=job_user.id,
        filename="invalid_corrupt.unknown_ext",
        content_bytes=b"\x00\x01\x02",
    )

    db_session.refresh(job)
    assert job.status == "failed"
    assert job.error_message is not None
    assert "No ingestion connector available" in job.error_message
