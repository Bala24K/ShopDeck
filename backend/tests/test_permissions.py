"""
Automated tests for RBAC and document permission filtering prior to LLM retrieval.
"""
import uuid
import pytest
from app.database.session import SessionLocal
from app.models.user import User
from app.services.document_service import ingest_document_synchronous
from app.search.document_search import search_documents_hybrid

pytestmark = pytest.mark.db  # isolated test DB only; see tests/conftest.py


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def users_fixture(db_session):
    admin = User(email=f"admin-{uuid.uuid4()}@shopdeck.local", role="admin")
    researcher = User(email=f"researcher-{uuid.uuid4()}@shopdeck.local", role="researcher")
    regular_user = User(email=f"user-{uuid.uuid4()}@shopdeck.local", role="user")

    db_session.add_all([admin, researcher, regular_user])
    db_session.commit()
    for u in [admin, researcher, regular_user]:
        db_session.refresh(u)

    yield {"admin": admin, "researcher": researcher, "user": regular_user}

    for u in [admin, researcher, regular_user]:
        db_session.delete(db_session.get(User, u.id))
    db_session.commit()


def test_permission_filtering_before_retrieval(db_session, users_fixture):
    admin = users_fixture["admin"]
    researcher = users_fixture["researcher"]
    regular = users_fixture["user"]

    # Ingest document restricted to admin only, created by admin
    secret_text = "Executive acquisition strategy and confidential financial projections."
    doc = ingest_document_synchronous(
        db_session,
        user_id=admin.id,
        filename="confidential_strategy.txt",
        content_bytes=secret_text.encode("utf-8"),
        title="Confidential Acquisition Plan",
        allowed_roles=["admin"],
    )

    # 1. Regular user searches: MUST return empty (filtered out in SQL)
    unauthorized_hits = search_documents_hybrid(
        db_session,
        query="acquisition strategy financial",
        user_id=regular.id,
        user_role="user",
        limit=5,
    )
    assert not any(h.document.id == doc.id for h in unauthorized_hits), "Unauthorized regular user received confidential doc"

    # 2. Researcher searches: MUST NOT return confidential document
    researcher_hits = search_documents_hybrid(
        db_session,
        query="acquisition strategy financial",
        user_id=researcher.id,
        user_role="researcher",
        limit=5,
    )
    assert not any(h.document.id == doc.id for h in researcher_hits), "Unauthorized researcher received confidential doc"

    # 3. Admin searches: MUST return the confidential document
    admin_hits = search_documents_hybrid(
        db_session,
        query="acquisition strategy financial",
        user_id=admin.id,
        user_role="admin",
        limit=5,
    )
    assert len(admin_hits) >= 1
    assert admin_hits[0].document.id == doc.id
