from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.engagement import Alert, AlertCondition
from app.models.product import Product
from app.models.store import Store
from app.schemas.product import AlertCreate, AlertOut
from app.models.user import User
from app.security.auth import get_current_user_optional

router = APIRouter(prefix="/alerts", tags=["alerts"])


@router.get("", response_model=list[AlertOut])
def list_alerts(db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    user_id = user.id
    return db.query(Alert).filter(Alert.user_id == user_id).order_by(Alert.created_at.desc()).all()


@router.post("", response_model=AlertOut, status_code=201)
def create_alert(payload: AlertCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    user_id = user.id

    product = (
        db.query(Product)
        .join(Store, Store.id == Product.store_id)
        .filter(Product.id == payload.product_id, Store.user_id == user_id)
        .first()
    )
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    if product.availability == "in_stock":
        raise HTTPException(status_code=400, detail="This product is already in stock")

    alert = Alert(
        user_id=user_id,
        product_id=payload.product_id,
        condition=AlertCondition.BACK_IN_STOCK.value,
        email=payload.email,
        enabled=True,
    )
    db.add(alert)
    db.commit()
    db.refresh(alert)
    return alert


@router.delete("/{alert_id}", status_code=204)
def delete_alert(alert_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    user_id = user.id
    alert = db.query(Alert).filter(Alert.id == alert_id, Alert.user_id == user_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    db.delete(alert)
    db.commit()
    return None
