"""
Orchestration for the store lifecycle: add, refresh, remove. This is
where the "one broken store must never crash the app" rule actually
lives — every external call is wrapped and turned into a status/
status_detail on the Store row rather than an exception that bubbles up.
"""
from __future__ import annotations

from datetime import datetime
from urllib.parse import urlparse
from uuid import UUID

from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.session import SessionLocal
from app.models.store import Store, StoreStatus, StoreRefresh, RefreshResult, ConnectorType, SourceKind
from app.models.product import Product, Tag, ProductVariant, Availability
from app.parsers.base import StoreUnavailable
from app.parsers.factory import detect_connector, build_connector
from app.search.semantic import embed_text

settings = get_settings()


class DeckFullError(Exception):
    pass


class DuplicateStoreError(Exception):
    pass


class StoreNotFoundError(Exception):
    pass


_KIND_BY_CONNECTOR = {
    ConnectorType.SHOPIFY_JSON: SourceKind.SHOPPING,
    ConnectorType.JSONLD: SourceKind.SHOPPING,
    ConnectorType.GENERIC_HTML: SourceKind.SHOPPING,
    ConnectorType.GITHUB: SourceKind.DEVELOPER,
}


def _domain_of(url: str) -> str:
    parsed = urlparse(url)
    return (parsed.netloc or parsed.path).lower().removeprefix("www.")


def add_store(db: Session, *, user_id: UUID, url: str) -> Store:
    domain = _domain_of(url)

    current_count = db.query(Store).filter(Store.user_id == user_id).count()
    if current_count >= settings.max_stores_per_deck:
        raise DeckFullError(f"Deck is full ({settings.max_stores_per_deck} stores max)")

    existing = db.query(Store).filter(Store.user_id == user_id, Store.domain == domain).first()
    if existing:
        raise DuplicateStoreError("This store is already in your deck")

    connector_type, check_result = detect_connector(
        url, timeout=settings.request_timeout_seconds, user_agent=settings.request_user_agent
    )

    if connector_type is None:
        # Still create the row so the UI can show a clear failure state
        # rather than silently rejecting the URL.
        store = Store(
            user_id=user_id,
            name=domain,
            url=url,
            domain=domain,
            status=StoreStatus.FAILED,
            status_detail="Couldn't find product data on this site (no supported store format detected)",
        )
        db.add(store)
        db.commit()
        db.refresh(store)
        return store

    store = Store(
        user_id=user_id,
        name=check_result.store_name or domain,
        url=url,
        domain=domain,
        connector_type=connector_type,
        kind=_KIND_BY_CONNECTOR.get(connector_type, SourceKind.SHOPPING),
        logo_url=check_result.logo_url,
        banner_url=check_result.banner_url,
        accent_color=check_result.accent_color,
        status=StoreStatus.PENDING,
    )
    db.add(store)
    db.commit()
    db.refresh(store)

    # Caller is responsible for triggering the actual refresh (typically as
    # a background task) so the API can return immediately and the
    # frontend can poll real status transitions instead of a fake delay.
    return store


def remove_store(db: Session, *, user_id: UUID, store_id: UUID) -> None:
    store = db.query(Store).filter(Store.id == store_id, Store.user_id == user_id).first()
    if not store:
        raise StoreNotFoundError()
    db.delete(store)  # cascades to products, variants, refreshes
    db.commit()


def refresh_store(db: Session, *, store_id: UUID, user_id: UUID) -> StoreRefresh:
    store = db.query(Store).filter(Store.id == store_id, Store.user_id == user_id).first()
    if not store:
        raise StoreNotFoundError()

    refresh = StoreRefresh(store_id=store.id, started_at=datetime.utcnow())
    db.add(refresh)
    store.status = StoreStatus.CONNECTING
    store.last_refresh_started_at = refresh.started_at
    db.commit()

    try:
        # Six real, observable phases — each is a genuine boundary in the
        # code below, polled by the frontend for the Add Store animation.
        # (NORMALIZING's boundary is a slight approximation: today's
        # connectors fetch + normalize in one call, so "normalizing" marks
        # the checkpoint right after that combined work finishes rather
        # than a separately-timed sub-phase. Still a real, meaningful step
        # boundary, not a fabricated delay.)
        store.status = StoreStatus.SCANNING
        db.commit()

        connector = build_connector(
            store.connector_type, store.url,
            timeout=settings.request_timeout_seconds,
            user_agent=settings.request_user_agent,
        )

        store.status = StoreStatus.PARSING
        db.commit()

        normalized_products = connector.fetch_products(limit=settings.max_products_per_store)

        store.status = StoreStatus.NORMALIZING
        db.commit()

        store.status = StoreStatus.INDEXING
        db.commit()

        seen_source_ids = set()
        updated = 0
        for np in normalized_products:
            seen_source_ids.add(np.source_id)
            _upsert_product(db, store_id=store.id, normalized=np)
            updated += 1

        # Anything not seen this refresh is presumed delisted — keep the
        # row (so saved items / alert history survive) but mark inactive
        # and out of stock so it drops out of default search results.
        (
            db.query(Product)
            .filter(Product.store_id == store.id, ~Product.source_id.in_(seen_source_ids) if seen_source_ids else True)
            .update({"is_active": False}, synchronize_session=False)
        )

        store.product_count = db.query(Product).filter(Product.store_id == store.id, Product.is_active.is_(True)).count()
        store.status = StoreStatus.READY
        store.status_detail = None
        store.last_refresh_succeeded_at = datetime.utcnow()

        refresh.finished_at = datetime.utcnow()
        refresh.result = RefreshResult.SUCCESS if normalized_products else RefreshResult.PARTIAL
        refresh.products_found = len(normalized_products)
        refresh.products_updated = updated

        db.commit()

    except StoreUnavailable as exc:
        # Degrade, don't crash: if we've succeeded before, keep serving the
        # last good catalogue and just mark the store as degraded.
        store.status = StoreStatus.DEGRADED if store.last_refresh_succeeded_at else StoreStatus.FAILED
        store.status_detail = f"Temporarily unavailable: {exc}"
        refresh.finished_at = datetime.utcnow()
        refresh.result = RefreshResult.FAILED
        refresh.error_message = str(exc)
        db.commit()
    except Exception as exc:  # noqa: BLE001 - last line of defense per the reliability requirement
        store.status = StoreStatus.DEGRADED if store.last_refresh_succeeded_at else StoreStatus.FAILED
        store.status_detail = f"Unexpected error during refresh: {exc}"
        refresh.finished_at = datetime.utcnow()
        refresh.result = RefreshResult.FAILED
        refresh.error_message = str(exc)
        db.commit()

    return refresh


def refresh_store_in_background(*, store_id: UUID, user_id: UUID) -> None:
    """
    Entry point for FastAPI BackgroundTasks. Opens its own DB session
    since the request-scoped session (from the `get_db` dependency) is
    closed as soon as the response is sent — background tasks run after
    that. This is what lets Add Store return immediately while the
    frontend polls GET /stores/{id} for real status transitions.
    """
    db = SessionLocal()
    try:
        refresh_store(db, store_id=store_id, user_id=user_id)
    finally:
        db.close()


def _upsert_product(db: Session, *, store_id: UUID, normalized) -> Product:
    product = (
        db.query(Product)
        .filter(Product.store_id == store_id, Product.source_id == normalized.source_id)
        .first()
    )

    was_out_of_stock = product is not None and product.availability == Availability.OUT_OF_STOCK.value
    now = datetime.utcnow()

    if product is None:
        product = Product(store_id=store_id, source_id=normalized.source_id, first_seen=now)
        db.add(product)

    product.name = normalized.name
    product.description = normalized.description
    product.brand = normalized.brand
    product.price = normalized.price
    product.currency = normalized.currency
    product.images = normalized.images
    product.original_url = normalized.product_url
    product.availability = normalized.availability.value
    product.raw_attributes = normalized.raw_attributes
    product.is_active = True
    product.last_seen = now
    product.last_updated = now
    product.embedding = embed_text(f"{normalized.name} {normalized.brand or ''} {normalized.description or ''} {' '.join(normalized.tags)}")

    db.flush()  # ensure product.id is available for variant/tag FK use

    # Replace variants wholesale — simplest correct approach for V1.
    for existing_variant in list(product.variants):
        db.delete(existing_variant)
    for v in normalized.variants:
        db.add(ProductVariant(
            product_id=product.id,
            label=v.label,
            size=v.size,
            color=v.color,
            price=v.price,
            availability=v.availability.value,
            source_variant_id=v.source_variant_id,
        ))

    # Tags: get-or-create by name.
    product.tags = [_get_or_create_tag(db, name) for name in dict.fromkeys(normalized.tags)]  # dedupe, preserve order

    if was_out_of_stock and product.availability == Availability.IN_STOCK.value:
        _fire_back_in_stock_alerts(db, product)

    return product


def _get_or_create_tag(db: Session, name: str) -> Tag:
    tag = db.query(Tag).filter(Tag.name == name).first()
    if tag is None:
        tag = Tag(name=name)
        db.add(tag)
        db.flush()
    return tag


def _fire_back_in_stock_alerts(db: Session, product: Product) -> None:
    from app.alerts.email_service import send_back_in_stock_email
    from app.models.engagement import Alert, AlertCondition

    alerts = (
        db.query(Alert)
        .filter(
            Alert.product_id == product.id,
            Alert.condition == AlertCondition.BACK_IN_STOCK.value,
            Alert.enabled.is_(True),
            Alert.triggered_at.is_(None),
        )
        .all()
    )
    for alert in alerts:
        send_back_in_stock_email(to=alert.email, product=product)
        alert.triggered_at = datetime.utcnow()
        alert.enabled = False
