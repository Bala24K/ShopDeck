"""
REST API endpoint for hybrid search over enterprise documents.
"""
from __future__ import annotations

from typing import Any
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.user import User
from app.search.document_search import DocumentSearchFilters, search_documents_hybrid
from app.security.auth import get_current_user_optional
from app.services.audit_service import log_audit_event

router = APIRouter(prefix="/search", tags=["search"])


@router.get("/documents")
def search_documents_endpoint(
    request: Request,
    query: str = Query(..., min_length=1, description="Search query string"),
    doc_type: str | None = Query(None, description="Optional doc_type filter e.g. pdf or txt"),
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """
    Executes hybrid search (PostgreSQL Full-Text + pgvector semantic) over documents,
    enforcing RBAC permissions.
    """
    user_role = getattr(current_user, "role", "user") or "user"
    filters = DocumentSearchFilters(
        doc_types=[doc_type] if doc_type else None,
    )

    scored_chunks = search_documents_hybrid(
        db,
        query=query,
        user_id=current_user.id,
        user_role=user_role,
        filters=filters,
        limit=limit,
    )

    log_audit_event(
        db,
        action="SEARCH",
        resource_type="document",
        user_id=current_user.id,
        details={
            "query_length": len(query),
            "result_count": len(scored_chunks),
            "doc_type_filter": doc_type,
        },
        ip_address=request.client.host if request.client else None,
    )

    return {
        "query": query,
        "count": len(scored_chunks),
        "results": [
            {
                "chunk_id": str(sc.chunk.id),
                "document_id": str(sc.document.id),
                "document_title": sc.document.title,
                "doc_type": sc.document.doc_type,
                "page_number": sc.chunk.page_number,
                "chunk_index": sc.chunk.chunk_index,
                "content": sc.chunk.content,
                "score": sc.score,
                "lexical_score": sc.lexical_score,
                "semantic_score": sc.semantic_score,
                "rank_lexical": sc.rank_lexical,
                "rank_semantic": sc.rank_semantic,
            }
            for sc in scored_chunks
        ],
    }
