from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.store import Store, StoreRefresh
from app.models.user import User
from app.schemas.store import StoreCreate, StoreOut, StoreRefreshOut, RefreshRunOut
from app.security.auth import get_current_user_optional
from app.services import store_service

router = APIRouter(prefix="/stores", tags=["stores"])


@router.get("", response_model=list[StoreOut])
def list_stores(db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    return db.query(Store).filter(Store.user_id == user.id).order_by(Store.created_at).all()


@router.get("/{store_id}", response_model=StoreOut)
def get_store(store_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    store = db.query(Store).filter(Store.id == store_id, Store.user_id == user.id).first()
    if not store:
        raise HTTPException(status_code=404, detail="Store not found")
    return store


@router.post("", response_model=StoreOut, status_code=201)
def add_store(payload: StoreCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    try:
        store = store_service.add_store(db, user_id=user.id, url=str(payload.url))
    except store_service.DeckFullError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except store_service.DuplicateStoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if store.status == "failed":
        # Nothing recognisable at this URL (or it was refused, e.g. a private
        # address). Don't keep it: a failed URL would occupy one of the deck's
        # 8 slots. Report the reason; the Add Store dialog shows it inline.
        reason = store.status_detail or "Couldn't add this store"
        db.delete(store)
        db.commit()
        raise HTTPException(status_code=422, detail=reason)

    # Connector detected: queue the real parse for the worker.
    store_service.enqueue_refresh(db, store_id=store.id, user_id=user.id)
    db.refresh(store)
    return store


@router.delete("/{store_id}", status_code=204)
def remove_store(store_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    try:
        store_service.remove_store(db, user_id=user.id, store_id=store_id)
    except store_service.StoreNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Store not found") from exc
    return None


@router.post("/{store_id}/refresh", response_model=StoreRefreshOut, status_code=202)
def refresh_store(store_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user_optional)):
    store = db.query(Store).filter(Store.id == store_id, Store.user_id == user.id).first()
    if not store:
        raise HTTPException(status_code=404, detail="Store not found")
    job, created = store_service.enqueue_refresh(db, store_id=store_id, user_id=user.id)
    return StoreRefreshOut(
        id=store.id, started_at=store.last_refresh_started_at or store.created_at, finished_at=None, result=None,
        products_found=None, products_updated=None, error_message=None,
        job_id=job.id, job_status=job.status, deduplicated=not created,
    )


@router.get("/{store_id}/refreshes", response_model=list[RefreshRunOut])
def list_refreshes(
    store_id: UUID,
    limit: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user_optional),
):
    """Refresh-run history for the operations dashboard (newest first)."""
    if not db.query(Store.id).filter(Store.id == store_id, Store.user_id == user.id).first():
        raise HTTPException(status_code=404, detail="Store not found")
    return db.execute(
        select(StoreRefresh).where(StoreRefresh.store_id == store_id).order_by(StoreRefresh.started_at.desc()).limit(limit)
    ).scalars().all()
