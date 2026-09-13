"""
Search Layers 1 & 2 from the roadmap: exact/keyword matching and
full-text ranking. Uses PostgreSQL's built-in text search (ts_vector /
ts_rank) rather than a separate search engine — plenty for
deck-scale catalogues (a handful of stores, low thousands of products),
and it's one less moving part to operate.
"""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session


def keyword_search(db: Session, *, user_id: UUID, query: str, store_ids: list[UUID] | None, limit: int) -> list[tuple[UUID, float]]:
    """Returns [(product_id, keyword_score)], scores in [0, 1], best first."""
    if not query.strip():
        return []

    store_filter = "AND p.store_id = ANY(:store_ids)" if store_ids else ""

    sql = text(f"""
        SELECT p.id,
               ts_rank_cd(
                   to_tsvector('english', coalesce(p.name, '') || ' ' || coalesce(p.brand, '') || ' ' || coalesce(p.description, '')),
                   plainto_tsquery('english', :query)
               ) AS score
        FROM products p
        JOIN stores s ON s.id = p.store_id
        WHERE s.user_id = :user_id
          AND p.is_active = true
          {store_filter}
          AND (
                to_tsvector('english', coalesce(p.name, '') || ' ' || coalesce(p.brand, '') || ' ' || coalesce(p.description, ''))
                    @@ plainto_tsquery('english', :query)
                OR p.name ILIKE :ilike_query
          )
        ORDER BY score DESC
        LIMIT :limit
    """)

    params = {"user_id": str(user_id), "query": query, "ilike_query": f"%{query}%", "limit": limit}
    if store_ids:
        params["store_ids"] = [str(s) for s in store_ids]

    rows = db.execute(sql, params).fetchall()
    if not rows:
        return []

    max_score = max(r.score for r in rows) or 1.0
    return [(r.id, (r.score / max_score) if max_score else 0.0) for r in rows]
