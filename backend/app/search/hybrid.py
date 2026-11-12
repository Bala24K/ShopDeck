"""
Hybrid product retrieval, entirely in SQL candidate generation:

  lexical arm   full-text match on the generated `search_tsv` column (GIN)
                plus an ILIKE substring fallback on name (pg_trgm GIN),
                ranked by ts_rank_cd
  semantic arm  nearest neighbours on `embedding` (pgvector HNSW, cosine),
                restricted to vectors from the current embedding model

Both arms apply every filter in SQL — owner, active, store, price range,
availability — so filtering never happens after a LIMIT. The two ranked
lists are fused with Reciprocal Rank Fusion:

    rrf(p) = w_kw / (k + rank_lexical(p)) + w_sem / (k + rank_semantic(p))

A product found only by the semantic arm must clear
`product_semantic_min_similarity`: a vector index always returns *some*
nearest neighbours, so without a floor a nonsense query would return
arbitrary products instead of "no matches".

The returned `score` is an interpretable [0, 1] blend
(w_kw * normalized ts_rank + w_sem * cosine similarity) for the UI; the
ORDER is by RRF.
"""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.models.product import Product
from app.search.semantic import EMBEDDING_MODEL, embed_text

settings = get_settings()


@dataclass
class ScoredProduct:
    product: Product
    score: float
    keyword_score: float
    semantic_score: float
    rank_lexical: int | None = None
    rank_semantic: int | None = None


def _filters(*, user_id, store_ids, min_price, max_price, availability) -> tuple[str, dict]:
    clauses = ["s.user_id = :user_id", "p.is_active"]
    params: dict = {"user_id": str(user_id)}
    if store_ids:
        clauses.append("p.store_id = ANY(CAST(:store_ids AS uuid[]))")
        params["store_ids"] = [str(s) for s in store_ids]
    if min_price is not None:
        clauses.append("p.price >= :min_price")
        params["min_price"] = min_price
    if max_price is not None:
        clauses.append("p.price <= :max_price")
        params["max_price"] = max_price
    if availability:
        clauses.append("p.availability = :availability")
        params["availability"] = availability
    return " AND ".join(clauses), params


def lexical_statement(where: str):
    return text(f"""
        SELECT p.id, ts_rank_cd(p.search_tsv, q) AS score
        FROM products p
        JOIN stores s ON s.id = p.store_id,
             plainto_tsquery('english', :query) AS q
        WHERE {where}
          AND (p.search_tsv @@ q OR p.name ILIKE :ilike)
        ORDER BY score DESC, p.id
        LIMIT :pool
    """)


def semantic_statement(where: str):
    return text(f"""
        SELECT p.id, 1 - (p.embedding <=> CAST(:vec AS vector)) AS similarity
        FROM products p
        JOIN stores s ON s.id = p.store_id
        WHERE {where}
          AND p.embedding IS NOT NULL
          AND p.embedding_model = :model
        ORDER BY p.embedding <=> CAST(:vec AS vector)
        LIMIT :pool
    """)


def search_products(
    db: Session,
    *,
    user_id: UUID,
    query: str,
    store_ids: list[UUID] | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    availability: str | None = None,
    limit: int = 40,
) -> list[ScoredProduct]:
    if not query.strip():
        return []

    where, params = _filters(user_id=user_id, store_ids=store_ids, min_price=min_price, max_price=max_price, availability=availability)
    pool = max(limit * 3, 60)
    params.update(query=query, ilike=f"%{query}%", pool=pool)

    lexical_rows = db.execute(lexical_statement(where), params).all()

    vector = "[" + ",".join(f"{x:.6f}" for x in embed_text(query)) + "]"
    # Let the HNSW scan keep going until enough rows survive the filters
    # (pgvector >= 0.8), instead of returning fewer than `pool` matches.
    db.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))
    semantic_rows = db.execute(semantic_statement(where), {**params, "vec": vector, "model": EMBEDDING_MODEL}).all()

    max_lex = max((float(r.score) for r in lexical_rows), default=0.0) or 1.0
    lexical = {r.id: (rank, float(r.score) / max_lex) for rank, r in enumerate(lexical_rows, start=1)}
    semantic = {r.id: (rank, max(0.0, float(r.similarity))) for rank, r in enumerate(semantic_rows, start=1)}

    k = settings.hybrid_rrf_k
    floor = settings.product_semantic_min_similarity
    fused: list[tuple[float, UUID]] = []
    for pid in set(lexical) | set(semantic):
        lex, sem = lexical.get(pid), semantic.get(pid)
        if lex is None and sem[1] < floor:
            continue
        rrf = (settings.keyword_weight / (k + lex[0]) if lex else 0.0) + (settings.semantic_weight / (k + sem[0]) if sem else 0.0)
        fused.append((rrf, pid))
    fused.sort(key=lambda t: (-t[0], str(t[1])))
    top = [pid for _, pid in fused[:limit]]
    if not top:
        return []

    products = {
        p.id: p for p in db.query(Product)
        .options(selectinload(Product.tags), selectinload(Product.variants))  # no per-result lazy loads
        .filter(Product.id.in_(top))
    }
    results = []
    for pid in top:
        lex, sem = lexical.get(pid), semantic.get(pid)
        kw = lex[1] if lex else 0.0
        sm = sem[1] if sem else 0.0
        results.append(ScoredProduct(
            product=products[pid],
            score=settings.keyword_weight * kw + settings.semantic_weight * sm,
            keyword_score=kw, semantic_score=sm,
            rank_lexical=lex[0] if lex else None, rank_semantic=sem[0] if sem else None,
        ))
    return results
