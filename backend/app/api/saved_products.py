from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session, selectinload

from app.database.session import get_db
from app.models.engagement import SavedProduct
from app.models.product import Product
from app.models.store import Store
from app.schemas.product import SavedProductOut, ProductOut
from app.models.user import User
from app.security.auth import get_current_user_optional

router = APIRouter(prefix="/saved-products", tags=["saved-products"])


class SavedProductCreate(BaseModel):
    product_id: UUID


@router.get("", response_model=list[SavedProductOut])
def list_saved(db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    user_id = user.id
    saved = (
        db.query(SavedProduct)
        .options(selectinload(SavedProduct.product).selectinload(Product.tags),
                 selectinload(SavedProduct.product).selectinload(Product.variants))
        .filter(SavedProduct.user_id == user_id)
        .order_by(SavedProduct.created_at.desc())
        .all()
    )
    return [
        SavedProductOut(id=s.id, created_at=s.created_at, product=ProductOut.from_product(s.product, is_saved=True))
        for s in saved
    ]


@router.post("", response_model=SavedProductOut, status_code=201)
def save_product(payload: SavedProductCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    user_id = user.id

    product = (
        db.query(Product)
        .join(Store, Store.id == Product.store_id)
        .filter(Product.id == payload.product_id, Store.user_id == user_id)
        .first()
    )
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    existing = (
        db.query(SavedProduct)
        .filter(SavedProduct.user_id == user_id, SavedProduct.product_id == payload.product_id)
        .first()
    )
    if existing:
        return SavedProductOut(id=existing.id, created_at=existing.created_at, product=ProductOut.from_product(product, is_saved=True))

    saved = SavedProduct(user_id=user_id, product_id=payload.product_id)
    db.add(saved)
    db.commit()
    db.refresh(saved)
    return SavedProductOut(id=saved.id, created_at=saved.created_at, product=ProductOut.from_product(product, is_saved=True))


@router.delete("/{product_id}", status_code=204)
def unsave_product(product_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    user_id = user.id
    saved = (
        db.query(SavedProduct)
        .filter(SavedProduct.user_id == user_id, SavedProduct.product_id == product_id)
        .first()
    )
    if not saved:
        raise HTTPException(status_code=404, detail="Not saved")
    db.delete(saved)
    db.commit()
    return None
