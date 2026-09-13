from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.product import Product
from app.models.store import Store
from app.models.engagement import SavedProduct
from app.schemas.product import ProductOut, SearchResponse, SearchResult
from app.services.current_user import get_current_user_id
from app.search.hybrid import search_products

router = APIRouter(tags=["products"])


@router.get("/search", response_model=SearchResponse)
def search(
    q: str = Query(..., min_length=1),
    store_id: list[UUID] | None = Query(None),
    min_price: float | None = None,
    max_price: float | None = None,
    limit: int = Query(40, le=200),
    db: Session = Depends(get_db),
):
    user_id = get_current_user_id(db)
    scored = search_products(
        db, user_id=user_id, query=q, store_ids=store_id,
        min_price=min_price, max_price=max_price, limit=limit,
    )

    saved_ids = {
        row.product_id
        for row in db.query(SavedProduct.product_id).filter(SavedProduct.user_id == user_id).all()
    }
    store_names = {s.id: s.name for s in db.query(Store).filter(Store.user_id == user_id).all()}
    stores_searched = db.query(Store).filter(Store.user_id == user_id, Store.status.in_(["ready", "degraded"])).count()

    results = [
        SearchResult(
            product=ProductOut.from_product(s.product, is_saved=s.product.id in saved_ids),
            score=round(s.score, 4),
            store_name=store_names.get(s.product.store_id, "Unknown store"),
        )
        for s in scored
    ]

    return SearchResponse(query=q, total_results=len(results), stores_searched=stores_searched, results=results)


@router.get("/products/{product_id}", response_model=ProductOut)
def get_product(product_id: UUID, db: Session = Depends(get_db)):
    user_id = get_current_user_id(db)
    product = (
        db.query(Product)
        .join(Store, Store.id == Product.store_id)
        .filter(Product.id == product_id, Store.user_id == user_id)
        .first()
    )
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    is_saved = (
        db.query(SavedProduct)
        .filter(SavedProduct.user_id == user_id, SavedProduct.product_id == product_id)
        .first()
        is not None
    )
    return ProductOut.from_product(product, is_saved=is_saved)
