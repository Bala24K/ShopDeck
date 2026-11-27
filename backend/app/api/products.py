from __future__ import annotations

import base64
import json
import time
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, literal, or_, select, text, tuple_
from sqlalchemy.orm import Session, selectinload

from app.database.session import get_db
from app.models.engagement import SavedProduct
from app.models.product import Product
from app.models.store import Store
from app.models.user import User
from app.schemas.product import ProductOut, SearchResponse, SearchResult
from app.search.hybrid import search_products
from app.security.auth import get_current_user_optional

router = APIRouter(tags=["products"])


class ProductAskBody(BaseModel):
    question: str = Field(min_length=2, max_length=2000)
    top_k: int = Field(6, ge=1, le=20)
    product_ids: list[UUID] | None = Field(default=None, max_length=200,
                                           description="Restrict to these products, e.g. the current search results")


@router.post("/products/ask")
def ask_about_products(body: ProductAskBody, request: Request, db: Session = Depends(get_db),
                       user: User = Depends(get_current_user_optional)):
    """RAG over the knowledge documents generated from your deck's
    catalogue. Without product_ids it searches the whole deck; with them,
    only those products (synced first, so the answer reflects current data)."""
    from app.api.rag import rag_engine
    from app.rag.schemas import RAGQueryRequest

    req = RAGQueryRequest(question=body.question, top_k=body.top_k, scope="deck", product_ids=body.product_ids)
    return rag_engine.ask(db, request=req, user=user, ip_address=request.client.host if request.client else None)


@router.get("/search", response_model=SearchResponse)
def search(
    q: str = Query(..., min_length=1),
    store_id: list[UUID] | None = Query(None),
    min_price: float | None = None,
    max_price: float | None = None,
    availability: str | None = Query(None, pattern="^(in_stock|out_of_stock|unknown)$"),
    limit: int = Query(40, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user_optional),
):
    started = time.perf_counter()
    scored = search_products(
        db, user_id=user.id, query=q, store_ids=store_id,
        min_price=min_price, max_price=max_price, availability=availability, limit=limit,
    )
    result_ids = [s.product.id for s in scored]
    saved_ids = set(db.execute(
        select(SavedProduct.product_id).where(SavedProduct.user_id == user.id, SavedProduct.product_id.in_(result_ids))
    ).scalars()) if result_ids else set()
    stores = db.execute(select(Store.id, Store.name, Store.status).where(Store.user_id == user.id)).all()
    store_names = {s.id: s.name for s in stores}
    stores_searched = sum(1 for s in stores if s.status in ("ready", "degraded"))

    results = [
        SearchResult(
            product=ProductOut.from_product(s.product, is_saved=s.product.id in saved_ids),
            score=round(s.score, 4),
            store_name=store_names.get(s.product.store_id, "Unknown store"),
        )
        for s in scored
    ]
    try:
        from app.observability.metrics import SEARCH_LATENCY
        SEARCH_LATENCY.labels(kind="product").observe(time.perf_counter() - started)
    except Exception:  # noqa: BLE001
        pass
    return SearchResponse(query=q, total_results=len(results), stores_searched=stores_searched, results=results)


# ---------------------------------------------------------------- catalogue (keyset pagination)

class CatalogueRow(BaseModel):
    id: UUID
    store_id: UUID
    store_name: str
    name: str
    brand: str | None
    price: float | None
    currency: str | None
    availability: str
    is_active: bool
    image: str | None
    original_url: str
    last_updated: datetime


class CataloguePage(BaseModel):
    items: list[CatalogueRow]
    next_cursor: str | None
    total: int | None = None


_SORT_COLUMNS = {"name": Product.name, "price": Product.price, "updated": Product.last_updated}


def _encode_cursor(value, row_id) -> str:
    if isinstance(value, datetime):
        value = {"dt": value.isoformat()}
    elif isinstance(value, Decimal):
        value = {"dec": str(value)}
    return base64.urlsafe_b64encode(json.dumps([value, str(row_id)]).encode()).decode()


def _decode_cursor(cursor: str):
    try:
        value, row_id = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        if isinstance(value, dict):
            value = datetime.fromisoformat(value["dt"]) if "dt" in value else Decimal(value["dec"])
        return value, UUID(row_id)
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid cursor") from exc


_ROW_COLUMNS = (
    Product.id, Product.store_id, Product.name, Product.brand, Product.price, Product.currency,
    Product.availability, Product.is_active, Product.images, Product.original_url, Product.last_updated,
    Store.name.label("store_name"),
)


def catalogue_filters(*, user_id, store_id=None, q=None, availability=None, min_price=None, max_price=None,
                      include_inactive=False) -> list:
    filters = [Store.user_id == user_id]
    if not include_inactive:
        # Plain boolean predicate, NOT `is_active IS true`: the catalogue indexes
        # are partial (WHERE is_active) and the planner cannot prove that
        # `IS true` implies that predicate, so it would fall back to a
        # sequential scan + sort (measured: 136 ms vs ~1 ms at 100k rows).
        filters.append(Product.is_active)
    if store_id:
        filters.append(Product.store_id.in_(store_id))
    if availability:
        filters.append(Product.availability == availability)
    if min_price is not None:
        filters.append(Product.price >= min_price)
    if max_price is not None:
        filters.append(Product.price <= max_price)
    if q and q.strip():
        filters.append(or_(
            text("products.search_tsv @@ plainto_tsquery('english', :catalogue_q)").bindparams(catalogue_q=q),
            Product.name.ilike(f"%{q}%"),
        ))
    return filters


def catalogue_statements(filters: list, *, sort: str, descending: bool, cursor_value, cursor_id, limit: int, null_tail: bool):
    """
    Keyset query for one page, written so PostgreSQL can walk an index in
    order and stop after `limit` rows (verified with EXPLAIN ANALYZE in
    bench/search_bench.py):

    * the boundary is a row comparison, (col, id) > (v, id), which is usable
      as an index condition; the equivalent OR-expansion is not;
    * name and last_updated are NOT NULL, so they are ordered without a NULLS
      clause and a DESC sort is a backward scan of the (col, id) index;
    * price is nullable and ordered NULLS LAST in both directions. Non-NULL
      prices are paged with the row comparison over (price, id) /
      (price DESC NULLS LAST, id DESC); the NULL tail is a separate phase
      ordered by id (`null_tail=True`).
    """
    column = _SORT_COLUMNS[sort]
    base = select(*_ROW_COLUMNS).join(Store, Store.id == Product.store_id).where(*filters)
    id_order = Product.id.desc() if descending else Product.id.asc()

    if null_tail:  # price IS NULL rows, after every non-NULL price
        stmt = base.where(column.is_(None))
        if cursor_id is not None:
            stmt = stmt.where(Product.id < cursor_id if descending else Product.id > cursor_id)
        return stmt.order_by(id_order).limit(limit)

    if sort == "price":
        base = base.where(column.is_not(None))
    if cursor_value is not None:
        boundary = tuple_(column, Product.id)
        target = tuple_(literal(cursor_value, type_=column.type), literal(cursor_id, type_=Product.id.type))
        base = base.where(boundary < target if descending else boundary > target)
    if sort == "price":
        ordering = column.desc().nulls_last() if descending else column.asc().nulls_last()
    else:
        ordering = column.desc() if descending else column.asc()
    return base.order_by(ordering, id_order).limit(limit)


@router.get("/products", response_model=CataloguePage)
def list_catalogue(
    store_id: list[UUID] | None = Query(None),
    q: str | None = Query(None, max_length=200),
    availability: str | None = Query(None, pattern="^(in_stock|out_of_stock|unknown)$"),
    min_price: float | None = None,
    max_price: float | None = None,
    include_inactive: bool = False,
    sort: Literal["name", "price", "updated"] = "name",
    order: Literal["asc", "desc"] = "asc",
    limit: int = Query(100, ge=1, le=500),
    cursor: str | None = None,
    include_total: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user_optional),
):
    """
    Server-side filtered, sorted catalogue for the data table. Keyset
    pagination on (sort column, id): page N costs the same as page 1, and
    rows inserted mid-scroll don't shift pages. `total` is opt-in because a
    filtered COUNT(*) is the expensive part at 100k rows.
    """
    descending = order == "desc"
    filters = catalogue_filters(user_id=user.id, store_id=store_id, q=q, availability=availability,
                                min_price=min_price, max_price=max_price, include_inactive=include_inactive)

    cursor_value = cursor_id = None
    in_null_tail = False
    if cursor:
        cursor_value, cursor_id = _decode_cursor(cursor)
        in_null_tail = sort == "price" and cursor_value is None

    want = limit + 1
    rows = []
    if not in_null_tail:
        rows = db.execute(catalogue_statements(filters, sort=sort, descending=descending, cursor_value=cursor_value,
                                               cursor_id=cursor_id, limit=want, null_tail=False)).all()
    if sort == "price" and len(rows) < want:
        rows += db.execute(catalogue_statements(filters, sort=sort, descending=descending, cursor_value=None,
                                                cursor_id=cursor_id if in_null_tail else None,
                                                limit=want - len(rows), null_tail=True)).all()

    page, has_more = rows[:limit], len(rows) > limit
    items = [
        CatalogueRow(
            id=r.id, store_id=r.store_id, store_name=r.store_name, name=r.name, brand=r.brand,
            price=float(r.price) if r.price is not None else None, currency=r.currency,
            availability=r.availability, is_active=r.is_active, image=(r.images or [None])[0],
            original_url=r.original_url, last_updated=r.last_updated,
        )
        for r in page
    ]
    sort_attr = {"name": "name", "price": "price", "updated": "last_updated"}[sort]
    next_cursor = _encode_cursor(getattr(page[-1], sort_attr), page[-1].id) if has_more else None

    total = None
    if include_total:
        total = db.execute(
            select(func.count()).select_from(Product).join(Store, Store.id == Product.store_id).where(*filters)
        ).scalar_one()
    return CataloguePage(items=items, next_cursor=next_cursor, total=total)


@router.get("/products/{product_id}", response_model=ProductOut)
def get_product(product_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    product = (
        db.query(Product)
        .options(selectinload(Product.tags), selectinload(Product.variants))
        .join(Store, Store.id == Product.store_id)
        .filter(Product.id == product_id, Store.user_id == user.id)
        .first()
    )
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    is_saved = db.query(SavedProduct.id).filter(
        SavedProduct.user_id == user.id, SavedProduct.product_id == product_id
    ).first() is not None
    return ProductOut.from_product(product, is_saved=is_saved)
