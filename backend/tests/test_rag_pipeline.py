"""
Automated tests for RAG pipeline, evidence separation, and citation attribution.
"""
import uuid
import pytest
from app.database.session import SessionLocal
from app.models.user import User
from app.rag.engine import RAGEngine
from app.rag.llm.resilient_client import ResilientLLMClient
from app.rag.llm.mock_llm import MockLLMProvider
from app.rag.schemas import RAGQueryRequest, EvidenceSnippet
from app.services.document_service import ingest_document_synchronous

pytestmark = pytest.mark.db  # isolated test DB only; see tests/conftest.py


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def rag_user(db_session):
    user = User(email=f"rag-{uuid.uuid4()}@shopdeck.local", role="researcher")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    yield user
    db_session.delete(db_session.get(User, user.id))
    db_session.commit()


def test_rag_end_to_end_synthesis_and_evidence_separation(db_session, rag_user):
    content = (
        "Project Apollo was an R&D initiative in 2025. "
        "It achieved a 40% reduction in database latency by deploying pgvector indexing."
    )
    doc = ingest_document_synchronous(
        db_session,
        user_id=rag_user.id,
        filename="apollo_initiative.txt",
        content_bytes=content.encode("utf-8"),
        title="Project Apollo Summary",
    )

    engine = RAGEngine()
    req = RAGQueryRequest(
        question="What was Project Apollo and what was its latency reduction?",
        document_ids=[doc.id],
        top_k=3,
    )
    response = engine.ask(db_session, request=req, user=rag_user)

    # 1. Structured Answer
    assert response.answer != ""
    assert response.grounded is True
    assert response.confidence_score > 0.0

    # 2. Strict evidence separation
    assert len(response.evidence) >= 1
    ev0 = response.evidence[0]
    assert ev0.document_id == doc.id
    assert ev0.source_index == 1
    assert "pgvector" in ev0.content

    # 3. Verified citations matching evidence
    assert len(response.citations) >= 1
    for c in response.citations:
        assert c.source_index == 1
        assert c.document_title == "Project Apollo Summary"


def test_disallow_invented_citations():
    # Verify that ResilientLLMClient strips fake/hallucinated source numbers
    evidence = [
        EvidenceSnippet(
            source_index=1,
            chunk_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            document_title="Doc 1",
            chunk_index=0,
            content="Evidence 1",
            relevance_score=0.9,
        ),
        EvidenceSnippet(
            source_index=2,
            chunk_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            document_title="Doc 2",
            chunk_index=0,
            content="Evidence 2",
            relevance_score=0.8,
        ),
    ]

    # LLM hallucinates source 99 and 7
    raw_citations = [1, 2, 99, 7]
    cleaned = ResilientLLMClient.validate_and_filter_citations(raw_citations, evidence)

    assert len(cleaned) == 2
    assert [c.source_index for c in cleaned] == [1, 2]
    assert not any(c.source_index in (99, 7) for c in cleaned)
