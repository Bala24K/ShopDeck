"""
Integration tests for Hybrid Search (PostgreSQL full-text + pgvector).
"""
import uuid
import pytest
from app.database.session import SessionLocal
from app.models.user import User
from app.models.document import Document
from app.services.document_service import ingest_document_synchronous
from app.search.document_search import search_documents_hybrid, DocumentSearchFilters

pytestmark = pytest.mark.db  # isolated test DB only; see tests/conftest.py


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def test_user(db_session):
    user = User(email=f"hybrid-test-{uuid.uuid4()}@shopdeck.local", role="researcher")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    yield user
    db_session.delete(db_session.get(User, user.id))
    db_session.commit()


def test_hybrid_search_end_to_end(db_session, test_user):
    # Ingest 2 distinct documents
    doc1_content = (
        "PostgreSQL pgvector extension enables vector similarity search. "
        "It supports L2 distance, inner product, and cosine distance for embeddings."
    )
    doc2_content = (
        "Celery and Redis provide distributed task queues for asynchronous job execution. "
        "Background workers process tasks independently from the web server."
    )

    d1 = ingest_document_synchronous(
        db_session,
        user_id=test_user.id,
        filename="pgvector_guide.md",
        content_bytes=doc1_content.encode("utf-8"),
        title="Pgvector Architecture Guide",
    )
    d2 = ingest_document_synchronous(
        db_session,
        user_id=test_user.id,
        filename="celery_worker.txt",
        content_bytes=doc2_content.encode("utf-8"),
        title="Distributed Worker Infrastructure",
    )

    # Search for vector concepts
    hits = search_documents_hybrid(
        db_session,
        query="pgvector similarity cosine",
        user_id=test_user.id,
        user_role="researcher",
        limit=5,
    )

    assert len(hits) >= 1
    top_hit = hits[0]
    assert top_hit.document.id == d1.id
    assert "pgvector" in top_hit.chunk.content.lower()
    assert top_hit.score > 0
    assert top_hit.semantic_score >= 0


def test_hybrid_search_metadata_filtering(db_session, test_user):
    content = "Kubernetes orchestration manages cloud native application containers."
    d_md = ingest_document_synchronous(
        db_session,
        user_id=test_user.id,
        filename="k8s.md",
        content_bytes=content.encode("utf-8"),
        title="K8s Whitepaper",
    )
    d_txt = ingest_document_synchronous(
        db_session,
        user_id=test_user.id,
        filename="k8s.txt",
        content_bytes=content.encode("utf-8"),
        title="K8s Text Note",
    )

    # Filter strictly for txt
    filters = DocumentSearchFilters(doc_types=["txt"])
    hits = search_documents_hybrid(
        db_session,
        query="containers",
        user_id=test_user.id,
        user_role="researcher",
        filters=filters,
        limit=10,
    )

    assert len(hits) >= 1
    for h in hits:
        assert h.document.doc_type == "txt"
        assert h.document.id != d_md.id
