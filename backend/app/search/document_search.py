"""
Enterprise Hybrid Search engine for Documents and Chunks.
Combines PostgreSQL Full-Text Search (lexical) with pgvector Cosine Distance (semantic)
using Reciprocal Rank Fusion (RRF) and weighted linear combination.
Enforces RBAC document permissions at the query level before retrieval.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session, joinedload

from app.config import get_settings
from app.models.document import Document, DocumentChunk
from app.search.embeddings.factory import get_embedding_provider

settings = get_settings()


@dataclass
class ScoredChunk:
    chunk: DocumentChunk
    document: Document
    score: float
    lexical_score: float
    semantic_score: float
    rank_lexical: int | None = None
    rank_semantic: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class DocumentSearchFilters:
    doc_types: list[str] | None = None
    document_ids: list[UUID] | None = None
    date_from: datetime | None = None
    date_to: datetime | None = None
    metadata_match: dict[str, Any] | None = None
    # Product knowledge scoping (app/knowledge): which kinds of document, and
    # optionally exactly which products/listings (e.g. the current results).
    source_kinds: list[str] | None = None
    product_ids: list[UUID] | None = None
    listing_ids: list[UUID] | None = None


def search_documents_hybrid(
    db: Session,
    *,
    query: str,
    user_id: UUID,
    user_role: str = "user",
    filters: DocumentSearchFilters | None = None,
    limit: int = 10,
    rrf_k: int | None = None,
    keyword_weight: float | None = None,
    semantic_weight: float | None = None,
) -> list[ScoredChunk]:
    """
    Executes hybrid retrieval:
      1. Lexical retrieval via PostgreSQL Full-Text Search on document_chunks.content & document.title.
      2. Vector semantic retrieval via pgvector <=> cosine distance on document_chunks.embedding.
      3. Permission filtering (RBAC) enforced directly in SQL.
      4. Reciprocal Rank Fusion (RRF) combining both signals.
    """
    if not query.strip():
        return []

    k_val = rrf_k or settings.hybrid_rrf_k
    w_kw = keyword_weight if keyword_weight is not None else settings.keyword_weight
    w_sem = semantic_weight if semantic_weight is not None else settings.semantic_weight

    # 1. Generate query embedding via modular provider
    embedding_provider = get_embedding_provider()
    query_vector = embedding_provider.embed_query(query)

    # Convert query_vector to pgvector string format: '[0.1, 0.2, ...]'
    vec_str = "[" + ",".join(f"{x:.6f}" for x in query_vector) + "]"

    # Prepare filter SQL fragments
    doc_filter_clauses = []
    sql_params: dict[str, Any] = {
        "user_id": str(user_id),
        "user_role": user_role,
        "query": query,
        "ilike_query": f"%{query}%",
        "limit_candidates": max(limit * 4, 40),
    }

    if filters:
        if filters.doc_types:
            doc_filter_clauses.append("d.doc_type = ANY(:doc_types)")
            sql_params["doc_types"] = filters.doc_types
        if filters.document_ids:
            doc_filter_clauses.append("CAST(d.id AS text) = ANY(:document_ids)")
            sql_params["document_ids"] = [str(did) for did in filters.document_ids]
        if filters.source_kinds:
            doc_filter_clauses.append("d.source_kind = ANY(:source_kinds)")
            sql_params["source_kinds"] = list(filters.source_kinds)
        scoped = []
        if filters.product_ids is not None:
            scoped.append("CAST(d.product_id AS text) = ANY(:product_ids)")
            sql_params["product_ids"] = [str(i) for i in filters.product_ids]
        if filters.listing_ids is not None:
            scoped.append("CAST(d.listing_id AS text) = ANY(:listing_ids)")
            sql_params["listing_ids"] = [str(i) for i in filters.listing_ids]
        if scoped:
            doc_filter_clauses.append("(" + " OR ".join(scoped) + ")")
        if filters.date_from:
            doc_filter_clauses.append("d.created_at >= :date_from")
            sql_params["date_from"] = filters.date_from
        if filters.date_to:
            doc_filter_clauses.append("d.created_at <= :date_to")
            sql_params["date_to"] = filters.date_to

    extra_doc_filters = ("AND " + " AND ".join(doc_filter_clauses)) if doc_filter_clauses else ""

    # 2. Lexical query with RBAC security filtering
    lexical_sql = text(f"""
        SELECT c.id AS chunk_id,
               ts_rank_cd(c.search_tsv || d.title_tsv, q) AS lex_score
        FROM document_chunks c
        JOIN documents d ON d.id = c.document_id,
             plainto_tsquery('english', :query) AS q
        WHERE d.status = 'ready'
          AND (
              d.user_id = :user_id 
              OR :user_role = ANY(d.allowed_roles) 
              OR '*' = ANY(d.allowed_roles)
              OR :user_role = 'admin'
          )
          {extra_doc_filters}
          AND (
              c.search_tsv @@ q
              OR d.title_tsv @@ q
              OR c.content ILIKE :ilike_query
              OR d.title ILIKE :ilike_query
          )
        ORDER BY lex_score DESC
        LIMIT :limit_candidates
    """)

    lexical_rows = db.execute(lexical_sql, sql_params).fetchall()
    lexical_ranks: dict[UUID, int] = {}
    lexical_scores: dict[UUID, float] = {}

    max_lex = max([r.lex_score for r in lexical_rows], default=1.0) or 1.0
    for rank, row in enumerate(lexical_rows, start=1):
        cid = row.chunk_id
        lexical_ranks[cid] = rank
        lexical_scores[cid] = float(row.lex_score) / max_lex

    # 3. Vector query with pgvector cosine distance <=>
    vector_params = dict(sql_params)
    vector_params["vec"] = vec_str
    vector_params["model"] = embedding_provider.model_id
    # Keep scanning the HNSW index until enough rows pass the RBAC/metadata
    # filters (pgvector >= 0.8) rather than silently returning fewer.
    db.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))

    vector_sql = text(f"""
        SELECT c.id AS chunk_id,
               (1 - (c.embedding <=> CAST(:vec AS vector))) AS sem_score
        FROM document_chunks c
        JOIN documents d ON d.id = c.document_id
        WHERE d.status = 'ready'
          AND c.embedding IS NOT NULL
          AND (c.embedding_model = :model OR c.embedding_model IS NULL)  -- NULL: legacy rows from before model tracking
          AND (
              d.user_id = :user_id 
              OR :user_role = ANY(d.allowed_roles) 
              OR '*' = ANY(d.allowed_roles)
              OR :user_role = 'admin'
          )
          {extra_doc_filters}
        ORDER BY c.embedding <=> CAST(:vec AS vector) ASC
        LIMIT :limit_candidates
    """)

    vector_rows = db.execute(vector_sql, vector_params).fetchall()
    vector_ranks: dict[UUID, int] = {}
    vector_scores: dict[UUID, float] = {}

    for rank, row in enumerate(vector_rows, start=1):
        cid = row.chunk_id
        vector_ranks[cid] = rank
        # Normalized similarity clamped to [0, 1]
        raw_score = float(row.sem_score)
        vector_scores[cid] = max(0.0, min(1.0, (raw_score + 1.0) / 2.0 if raw_score < 0 else raw_score))

    # 4. Reciprocal Rank Fusion (RRF) & Score Combination
    all_candidate_ids = set(lexical_ranks.keys()).union(vector_ranks.keys())
    if not all_candidate_ids:
        return []

    # Load chunk and document entities
    chunks = (
        db.query(DocumentChunk)
        .options(joinedload(DocumentChunk.document))  # one query, no per-chunk document load
        .filter(DocumentChunk.id.in_(list(all_candidate_ids)))
        .all()
    )
    chunks_by_id = {c.id: c for c in chunks}

    scored_results: list[ScoredChunk] = []

    for cid in all_candidate_ids:
        chunk = chunks_by_id.get(cid)
        if chunk is None:
            continue

        r_lex = lexical_ranks.get(cid)
        r_vec = vector_ranks.get(cid)

        # Reciprocal Rank Score
        rrf_lex = (1.0 / (k_val + r_lex)) if r_lex is not None else 0.0
        rrf_vec = (1.0 / (k_val + r_vec)) if r_vec is not None else 0.0

        rrf_combined = (w_kw * rrf_lex) + (w_sem * rrf_vec)

        # Normalized linear score for interpretability
        raw_lex_score = lexical_scores.get(cid, 0.0)
        raw_sem_score = vector_scores.get(cid, 0.0)
        combined_score = (w_kw * raw_lex_score) + (w_sem * raw_sem_score)

        # Final score prioritizes RRF with combined score tie-breaking
        final_score = (rrf_combined * 100.0) + (combined_score * 0.1)

        scored_results.append(
            ScoredChunk(
                chunk=chunk,
                document=chunk.document,
                score=round(final_score, 4),
                lexical_score=round(raw_lex_score, 4),
                semantic_score=round(raw_sem_score, 4),
                rank_lexical=r_lex,
                rank_semantic=r_vec,
                metadata=chunk.metadata_json or {},
            )
        )

    scored_results.sort(key=lambda s: s.score, reverse=True)
    return scored_results[:limit]
