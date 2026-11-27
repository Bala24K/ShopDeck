"""
RAG Engine orchestrating hybrid retrieval, RBAC enforcement, grounded synthesis,
citation validation, and audit logging.
"""
from __future__ import annotations

import logging
import time
from uuid import UUID

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.user import User
from app.rag.llm.base import BaseLLMProvider
from app.rag.llm.mock_llm import MockLLMProvider
from app.rag.llm.openai_llm import GeminiLLMProvider, OpenAILLMProvider
from app.rag.llm.resilient_client import ResilientLLMClient
from app.rag.schemas import (
    Citation,
    EvidenceSnippet,
    RAGQueryRequest,
    RAGResponse,
)
from app.search.document_search import DocumentSearchFilters, search_documents_hybrid
from app.services.audit_service import log_audit_event

logger = logging.getLogger("shopdeck.rag.engine")
settings = get_settings()


def get_default_llm_client() -> ResilientLLMClient:
    """Configures primary and fallback LLM providers according to settings."""
    primary_provider: BaseLLMProvider
    if settings.llm_provider == "openai" and settings.openai_api_key:
        primary_provider = OpenAILLMProvider()
    elif settings.llm_provider == "gemini" and settings.gemini_api_key:
        primary_provider = GeminiLLMProvider()
    else:
        if settings.llm_provider not in ("mock", ""):
            logger.warning("LLM_PROVIDER=%s but its API key is not set; using the offline mock", settings.llm_provider)
        primary_provider = MockLLMProvider(name="mock-grounded-v1")

    # Local deterministic provider acts as automatic fallback
    fallback_provider = MockLLMProvider(name="mock-fallback-v1")

    return ResilientLLMClient(
        primary_provider=primary_provider,
        fallback_provider=fallback_provider,
        max_retries=settings.llm_max_retries,
    )


SCOPE_KINDS: dict[str, list[str] | None] = {
    "all": None,
    "documents": ["upload"],
    "deck": ["catalogue_product"],
    "research": ["discovery_listing"],
}

MAX_ON_DEMAND_SYNC = 120


def refresh_scoped_knowledge(db: Session, *, request: RAGQueryRequest, user: User) -> dict | None:
    """On-demand sync for an explicitly scoped question. Bounded (at most
    MAX_ON_DEMAND_SYNC sources) and cheap when nothing changed (hash skip).
    Catalogue products are only synced for their owner (or an admin)."""
    from sqlalchemy import select

    from app.knowledge.sync import sync_listing_documents, sync_product_documents
    from app.models.product import Product
    from app.models.store import Store

    out: dict = {}
    try:
        if request.product_ids:
            q = select(Product.id).join(Store, Store.id == Product.store_id).where(
                Product.id.in_(request.product_ids[:MAX_ON_DEMAND_SYNC]))
            if (getattr(user, "role", "user") or "user") != "admin":
                q = q.where(Store.user_id == user.id)
            out["products"] = sync_product_documents(db, db.execute(q).scalars().all()).to_dict()
        if request.listing_ids:
            out["listings"] = sync_listing_documents(db, request.listing_ids[:MAX_ON_DEMAND_SYNC]).to_dict()
    except Exception:  # noqa: BLE001 - answer from what is indexed rather than fail the question
        db.rollback()
        logger.exception("on-demand knowledge sync failed")
        out["error"] = "knowledge sync failed; answered from already indexed documents"
    return out or None


class RAGEngine:
    def __init__(self, llm_client: ResilientLLMClient | None = None):
        self.llm_client = llm_client or get_default_llm_client()

    def ask(
        self,
        db: Session,
        *,
        request: RAGQueryRequest,
        user: User,
        ip_address: str | None = None,
    ) -> RAGResponse:
        start_time = time.perf_counter()

        user_role = getattr(user, "role", "user") or "user"

        # 1. Permission-enforced Hybrid Retrieval
        filters = DocumentSearchFilters(
            doc_types=request.doc_types,
            document_ids=request.document_ids,
            source_kinds=SCOPE_KINDS.get(request.scope),
            product_ids=request.product_ids,
            listing_ids=request.listing_ids,
        )
        # Scoped to specific products/listings (current results): make sure
        # their knowledge documents exist and are current before retrieving,
        # rather than depending on the worker having caught up.
        knowledge = refresh_scoped_knowledge(db, request=request, user=user)

        scored_chunks = search_documents_hybrid(
            db,
            query=request.question,
            user_id=user.id,
            user_role=user_role,
            filters=filters,
            limit=request.top_k,
        )

        # 2. Package strictly separated evidence
        evidence: list[EvidenceSnippet] = []
        for idx, sc in enumerate(scored_chunks, start=1):
            evidence.append(
                EvidenceSnippet(
                    source_index=idx,
                    chunk_id=sc.chunk.id,
                    document_id=sc.document.id,
                    document_title=sc.document.title,
                    page_number=sc.chunk.page_number,
                    chunk_index=sc.chunk.chunk_index,
                    content=sc.chunk.content,
                    relevance_score=sc.score,
                    source_kind=sc.document.source_kind or "upload",
                    source_uri=sc.document.source_uri if (sc.document.source_kind or "upload") != "upload" else None,
                    section=(sc.chunk.metadata_json or {}).get("section"),
                    product_id=sc.document.product_id,
                    listing_id=sc.document.listing_id,
                )
            )

        # 3. Resilient synthesis with anti-hallucination guardrails
        raw_result, model_name, warning_msg = self.llm_client.execute_with_resilience(
            question=request.question,
            evidence=evidence,
        )

        # 4. Strict Citation Filtering: disallow inventing citations
        raw_citations = raw_result.get("citations", [])
        verified_citations: list[Citation] = ResilientLLMClient.validate_and_filter_citations(
            raw_citations=raw_citations,
            evidence=evidence,
        )

        latency_ms = round((time.perf_counter() - start_time) * 1000.0, 2)

        # 5. Audit Logging (Guaranteed zero leakage of proprietary text or keys)
        log_audit_event(
            db,
            action="RAG_QUERY",
            resource_type="rag",
            resource_id=None,
            user_id=user.id,
            details={
                "question_length": len(request.question),
                "chunks_retrieved": len(evidence),
                "citations_count": len(verified_citations),
                "model_used": model_name,
                "latency_ms": latency_ms,
                "grounded": raw_result.get("grounded", True),
                "scope": request.scope,
                "knowledge_sync": knowledge,
            },
            ip_address=ip_address,
        )

        return RAGResponse(
            question=request.question,
            answer=raw_result.get("answer", ""),
            evidence=evidence,
            citations=verified_citations,
            grounded=bool(raw_result.get("grounded", True)),
            confidence_score=float(raw_result.get("confidence", 1.0)),
            model_used=model_name,
            latency_ms=latency_ms,
            warning=warning_msg,
        )
