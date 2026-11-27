"""
Pydantic schemas for RAG requests, structured LLM responses, and source citations.
Enforces strict validation on LLM output and separation of evidence from generation.
"""
from __future__ import annotations

from typing import Any, Literal
from uuid import UUID
from pydantic import BaseModel, Field


class RAGQueryRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=2000, description="The user query or question")
    top_k: int = Field(5, ge=1, le=20, description="Maximum number of context chunks to retrieve")
    doc_types: list[str] | None = Field(None, description="Optional filter by document type (e.g. pdf, txt)")
    document_ids: list[UUID] | None = Field(None, description="Optional filter by specific document IDs")
    scope: Literal["all", "documents", "deck", "research"] = Field(
        "all",
        description="all: everything you can read · documents: uploaded documents only · "
                    "deck: documents generated from your deck's catalogue products · "
                    "research: documents generated from discovery listings",
    )
    product_ids: list[UUID] | None = Field(None, max_length=200, description="Restrict to these catalogue products' documents")
    listing_ids: list[UUID] | None = Field(None, max_length=200, description="Restrict to these discovery listings' documents")


class EvidenceSnippet(BaseModel):
    source_index: int = Field(..., description="1-indexed identifier for citation mapping")
    chunk_id: UUID = Field(..., description="Unique chunk UUID")
    document_id: UUID = Field(..., description="Unique document UUID")
    document_title: str = Field(..., description="Title of the source document")
    page_number: int | None = Field(None, description="Page number if applicable")
    chunk_index: int = Field(..., description="Index of the chunk in the document")
    content: str = Field(..., description="Exact retrieved text snippet")
    relevance_score: float = Field(..., description="Hybrid search relevance score")
    source_kind: str = Field("upload", description="upload | catalogue_product | discovery_listing")
    source_uri: str | None = Field(None, description="Original source: the product page for product documents")
    section: str | None = Field(None, description="Product document section (overview, specifications, reviews, ...)")
    product_id: UUID | None = None
    listing_id: UUID | None = None


class Citation(BaseModel):
    source_index: int = Field(..., description="Referenced source index in retrieved evidence")
    document_title: str = Field(..., description="Title of the verified source document")
    page_number: int | None = Field(None, description="Verified page number")
    claim: str | None = Field(None, description="Claim or statement supported by this source")
    source_kind: str = "upload"
    source_uri: str | None = None
    product_id: UUID | None = None
    listing_id: UUID | None = None


class RAGResponse(BaseModel):
    question: str
    answer: str
    evidence: list[EvidenceSnippet] = Field(
        ...,
        description="The strictly separated ground-truth evidence retrieved from documents"
    )
    citations: list[Citation] = Field(
        default_factory=list,
        description="Validated source citations matching retrieved evidence"
    )
    grounded: bool = Field(True, description="True if answer is supported by retrieved evidence")
    confidence_score: float = Field(1.0, ge=0.0, le=1.0)
    model_used: str
    latency_ms: float
    warning: str | None = None
