from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.schemas.store import StoreCreate, StoreOut, StoreRefreshOut
from app.services import store_service
from app.services.current_user import get_current_user_id
from app.models.store import Store

router = APIRouter(prefix="/stores", tags=["stores"])


@router.get("", response_model=list[StoreOut])
def list_stores(db: Session = Depends(get_db)):
    user_id = get_current_user_id(db)
    stores = db.query(Store).filter(Store.user_id == user_id).order_by(Store.created_at).all()
    return stores


@router.get("/{store_id}", response_model=StoreOut)
def get_store(store_id: UUID, db: Session = Depends(get_db)):
    user_id = get_current_user_id(db)
    store = db.query(Store).filter(Store.id == store_id, Store.user_id == user_id).first()
    if not store:
        raise HTTPException(status_code=404, detail="Store not found")
    return store


@router.post("", response_model=StoreOut, status_code=201)
def add_store(payload: StoreCreate, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    user_id = get_current_user_id(db)
    try:
        store = store_service.add_store(db, user_id=user_id, url=str(payload.url))
    except store_service.DeckFullError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except store_service.DuplicateStoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if store.status == "pending":  # connector was detected fine; kick off the real parse
        background_tasks.add_task(store_service.refresh_store_in_background, store_id=store.id, user_id=user_id)

    return store


@router.delete("/{store_id}", status_code=204)
def remove_store(store_id: UUID, db: Session = Depends(get_db)):
    user_id = get_current_user_id(db)
    try:
        store_service.remove_store(db, user_id=user_id, store_id=store_id)
    except store_service.StoreNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Store not found") from exc
    return None


@router.post("/{store_id}/refresh", response_model=StoreRefreshOut)
def refresh_store(store_id: UUID, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    user_id = get_current_user_id(db)
    store = db.query(Store).filter(Store.id == store_id, Store.user_id == user_id).first()
    if not store:
        raise HTTPException(status_code=404, detail="Store not found")

    background_tasks.add_task(store_service.refresh_store_in_background, store_id=store_id, user_id=user_id)
    return StoreRefreshOut(id=store.id, started_at=store.last_refresh_started_at or store.created_at, finished_at=None, result=None, products_found=None, products_updated=None, error_message=None)
