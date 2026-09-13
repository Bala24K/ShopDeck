"""
Combines Layer 1/2 (keyword) and Layer 3 (semantic) into one ranked list.
The 70/30 keyword/semantic split is an initial tunable default, not a
scientifically derived constant — see app/config.py.
"""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.product import Product
from app.search.keyword import keyword_search
from app.search.semantic import embed_text, cosine_similarity

settings = get_settings()


@dataclass
class ScoredProduct:
    product: Product
    score: float
    keyword_score: float
    semantic_score: float


def search_products(
    db: Session,
    *,
    user_id: UUID,
    query: str,
    store_ids: list[UUID] | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    limit: int = 40,
) -> list[ScoredProduct]:
    if not query.strip():
        return []

    # Cast a wide net with keyword search, then re-rank the candidate pool
    # with semantic similarity — cheaper than computing semantic distance
    # against the entire catalogue on every keystroke.
    candidate_pool_size = max(limit * 5, 100)
    keyword_hits = keyword_search(db, user_id=user_id, query=query, store_ids=store_ids, limit=candidate_pool_size)

    if not keyword_hits:
        return []

    candidate_ids = [pid for pid, _ in keyword_hits]
    keyword_scores = dict(keyword_hits)

    products = db.query(Product).filter(Product.id.in_(candidate_ids)).all()
    products_by_id = {p.id: p for p in products}

    query_embedding = embed_text(query)

    scored: list[ScoredProduct] = []
    for pid in candidate_ids:
        product = products_by_id.get(pid)
        if product is None:
            continue
        if min_price is not None and (product.price is None or float(product.price) < min_price):
            continue
        if max_price is not None and (product.price is None or float(product.price) > max_price):
            continue

        kw_score = keyword_scores.get(pid, 0.0)
        sem_score = cosine_similarity(query_embedding, product.embedding) if product.embedding else 0.0
        combined = settings.keyword_weight * kw_score + settings.semantic_weight * sem_score

        scored.append(ScoredProduct(product=product, score=combined, keyword_score=kw_score, semantic_score=sem_score))

    scored.sort(key=lambda s: s.score, reverse=True)
    return scored[:limit]
