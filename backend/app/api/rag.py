"""
REST API endpoints for RAG (Retrieval-Augmented Generation) question answering.
Provides both /ask (root level alias) and /rag/ask endpoints.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.user import User
from app.rag.engine import RAGEngine
from app.rag.schemas import RAGQueryRequest, RAGResponse
from app.security.auth import get_current_user_optional

router = APIRouter(tags=["rag"])
rag_engine = RAGEngine()


@router.post("/ask", response_model=RAGResponse)
@router.post("/rag/ask", response_model=RAGResponse)
def ask_question(
    query_req: RAGQueryRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """
    Submits a user question to the RAG pipeline.
    Retrieves contextually relevant document chunks via hybrid search,
    synthesizes a grounded answer with anti-hallucination guardrails,
    and returns source citations strictly separated from evidence.
    """
    client_ip = request.client.host if request.client else None
    return rag_engine.ask(
        db,
        request=query_req,
        user=current_user,
        ip_address=client_ip,
    )
