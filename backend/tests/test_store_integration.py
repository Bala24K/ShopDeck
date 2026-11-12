"""
Integration test: exercises the real pipeline —
    URL -> connector detection -> fetch -> normalize -> DB upsert
against a local mock storefront (see mock_store_server.py) and the real
Postgres database configured in app.config. This is the Milestone 3
requirement made concrete: "don't move forward until URL -> products ->
normalized data -> DB -> correct original URLs works reliably."

Uses a throwaway user (unique email) and cleans up after itself so it's
safe to re-run against the dev database.
"""
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest

from app.database.session import SessionLocal
from app.models.user import User
from app.models.store import Store
from app.models.product import Product
from app.services import store_service

pytestmark = pytest.mark.db  # isolated test DB only; see tests/conftest.py

MOCK_PORT = 8899
MOCK_URL = f"http://127.0.0.1:{MOCK_PORT}"


@pytest.fixture(scope="module")
def mock_store_server():
    script = Path(__file__).parent / "mock_store_server.py"
    proc = subprocess.Popen([sys.executable, str(script), str(MOCK_PORT)])
    for _ in range(20):
        try:
            httpx.get(f"{MOCK_URL}/", timeout=0.5)
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    yield MOCK_URL
    proc.terminate()
    proc.wait(timeout=5)


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def throwaway_user(db_session):
    user = User(email=f"test-{uuid.uuid4()}@shopdeck.local")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    yield user
    # cascades to stores/products/etc.
    db_session.delete(db_session.query(User).get(user.id))
    db_session.commit()


def test_add_store_end_to_end(mock_store_server, db_session, throwaway_user):
    store = store_service.add_store(db_session, user_id=throwaway_user.id, url=mock_store_server)
    assert store.status == "pending"  # refresh is triggered separately (background task in the real API)

    store_service.refresh_store(db_session, store_id=store.id, user_id=throwaway_user.id)
    db_session.refresh(store)

    assert store.status == "ready", f"expected ready, got {store.status}: {store.status_detail}"
    assert store.connector_type == "shopify_json"
    assert store.product_count == 3  # 2 well-formed + 1 gracefully-degraded malformed product

    products = db_session.query(Product).filter(Product.store_id == store.id).all()
    names = {p.name for p in products}
    assert "Eclipse Oversized Tee" in names
    assert "Wanderer Denim Jacket" in names

    tee = next(p for p in products if p.name == "Eclipse Oversized Tee")
    assert tee.original_url == f"{mock_store_server}/products/eclipse-oversized-tee"
    assert float(tee.price) == 1499.00
    assert tee.availability == "in_stock"
    assert len(tee.variants) == 3
    assert tee.embedding is not None and len(tee.embedding) > 0


def test_refresh_marks_delisted_products_inactive(mock_store_server, db_session, throwaway_user):
    store = store_service.add_store(db_session, user_id=throwaway_user.id, url=mock_store_server)
    store_service.refresh_store(db_session, store_id=store.id, user_id=throwaway_user.id)
    # Manually add a product that won't be in the next refresh's payload.
    from app.models.product import Product as ProductModel
    ghost = ProductModel(
        store_id=store.id, source_id="ghost-999", name="Discontinued Item",
        original_url=f"{mock_store_server}/products/ghost", images=[], is_active=True,
    )
    db_session.add(ghost)
    db_session.commit()

    store_service.refresh_store(db_session, store_id=store.id, user_id=throwaway_user.id)
    db_session.refresh(ghost)

    assert ghost.is_active is False


def test_duplicate_store_rejected(mock_store_server, db_session, throwaway_user):
    store_service.add_store(db_session, user_id=throwaway_user.id, url=mock_store_server)
    with pytest.raises(store_service.DuplicateStoreError):
        store_service.add_store(db_session, user_id=throwaway_user.id, url=mock_store_server)


def test_unreachable_store_fails_without_crashing(db_session, throwaway_user):
    # Port 8898 is deliberately not running anything.
    store = store_service.add_store(db_session, user_id=throwaway_user.id, url="http://127.0.0.1:8898")
    assert store.status == "failed"
    assert store.status_detail is not None
