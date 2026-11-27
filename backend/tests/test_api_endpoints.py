"""
Automated integration tests for REST API endpoints: Auth, Documents, Jobs, RAG, and Audit logging.
"""
import uuid
import pytest
from fastapi.testclient import TestClient

from app.database.session import SessionLocal
from app.main import app
from app.models.audit import AuditLog
from app.models.user import User

pytestmark = pytest.mark.db  # isolated test DB only; see tests/conftest.py

client = TestClient(app)


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    session.close()


def test_auth_register_login_and_me(db_session):
    unique_email = f"api-user-{uuid.uuid4()}@shopdeck.local"
    # 1. Register
    reg_resp = client.post(
        "/auth/register",
        json={"email": unique_email, "password": "SecurePassword123!"},
    )
    assert reg_resp.status_code == 200
    assert reg_resp.json()["role"] == "user"
    token = reg_resp.json()["access_token"]
    user_id = reg_resp.json()["user_id"]

    # Roles are granted by an administrator, never chosen at registration
    from app.security.set_role import main as set_role
    assert set_role([unique_email, "researcher"]) == 0

    # 2. Login
    login_resp = client.post(
        "/auth/login",
        json={"email": unique_email, "password": "SecurePassword123!"},
    )
    assert login_resp.status_code == 200
    assert login_resp.json()["access_token"] is not None

    # 3. GET /auth/me with Bearer token
    headers = {"Authorization": f"Bearer {token}"}
    me_resp = client.get("/auth/me", headers=headers)
    assert me_resp.status_code == 200
    assert me_resp.json()["email"] == unique_email
    assert me_resp.json()["role"] == "researcher"

    # Cleanup
    db_session.delete(db_session.get(User, uuid.UUID(user_id)))
    db_session.commit()


def test_document_ingestion_and_search_endpoints(db_session):
    unique_email = f"doc-user-{uuid.uuid4()}@shopdeck.local"
    reg_resp = client.post(
        "/auth/register",
        json={"email": unique_email, "password": "SecurePassword123!", "role": "user"},
    )
    token = reg_resp.json()["access_token"]
    user_id = reg_resp.json()["user_id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Ingest synchronous
    ingest_resp = client.post(
        "/documents/ingest-text",
        headers=headers,
        json={
            "title": "Quantum Cryptography Overview",
            "content": "Quantum key distribution (QKD) utilizes quantum entanglement for uncrackable communication channels.",
            "filename": "qkd.txt",
            "sync": True,
        },
    )
    assert ingest_resp.status_code == 202
    assert ingest_resp.json()["status"] == "ready"
    doc_id = ingest_resp.json()["document_id"]

    # 2. GET /documents
    docs_resp = client.get("/documents", headers=headers)
    assert docs_resp.status_code == 200
    assert any(d["id"] == doc_id for d in docs_resp.json())

    # 3. GET /documents/{id}
    detail_resp = client.get(f"/documents/{doc_id}", headers=headers)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["title"] == "Quantum Cryptography Overview"

    # 4. Search documents
    search_resp = client.get("/search/documents?query=entanglement", headers=headers)
    assert search_resp.status_code == 200
    assert search_resp.json()["count"] >= 1
    assert "quantum" in search_resp.json()["results"][0]["content"].lower()

    # 5. RAG /ask
    rag_resp = client.post(
        "/ask",
        headers=headers,
        json={"question": "What is quantum key distribution?", "top_k": 3},
    )
    assert rag_resp.status_code == 200
    rag_data = rag_resp.json()
    assert rag_data["answer"] != ""
    assert len(rag_data["evidence"]) >= 1
    assert rag_data["grounded"] is True

    # 6. Verify Audit Logs: ensure sensitive credentials or body text are not leaked
    audit_logs = db_session.query(AuditLog).filter(AuditLog.user_id == uuid.UUID(user_id)).all()
    assert len(audit_logs) >= 2  # USER_REGISTER, INGEST, SEARCH, RAG_QUERY
    for log in audit_logs:
        details_str = str(log.details)
        assert "SecurePassword123!" not in details_str
        assert "password" not in log.details or "[REDACTED" in str(log.details.get("password"))

    # Cleanup
    db_session.delete(db_session.get(User, uuid.UUID(user_id)))
    db_session.commit()
