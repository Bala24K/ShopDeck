"""
Unlike the shopping connectors (only testable against a local mock — see
test_store_integration.py), GitHub's API is a real, always-reachable
public endpoint, so this test exercises the actual live pipeline:

    real GitHub URL -> GitHubConnector -> real API -> normalize -> DB

Unauthenticated calls are rate-limited to 60/hour per IP. If that's
already exhausted (shared CI/sandbox IPs can hit this), the test skips
rather than failing — a rate limit here says nothing about whether the
code is correct.
"""
import uuid

import httpx
import pytest

from app.database.session import SessionLocal
from app.models.user import User
from app.models.product import Product
from app.services import store_service

GITHUB_ORG_URL = "https://github.com/anthropics"


def _github_quota_available() -> bool:
    try:
        resp = httpx.get("https://api.github.com/rate_limit", timeout=5)
        return resp.status_code == 200 and resp.json()["rate"]["remaining"] > 3
    except httpx.HTTPError:
        return False


pytestmark = [
    pytest.mark.db,  # isolated test DB only; see tests/conftest.py
    pytest.mark.skipif(not _github_quota_available(), reason="GitHub API rate limit exhausted for this IP"),
]


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def throwaway_user(db_session):
    user = User(email=f"test-github-{uuid.uuid4()}@shopdeck.local")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    yield user
    db_session.delete(db_session.query(User).get(user.id))
    db_session.commit()


def test_add_github_org_as_source_end_to_end(db_session, throwaway_user):
    store = store_service.add_store(db_session, user_id=throwaway_user.id, url=GITHUB_ORG_URL)

    assert store.connector_type == "github"
    assert store.kind == "developer"
    assert store.status == "pending"  # refresh is a separate step (background task in the real API)

    store_service.refresh_store(db_session, store_id=store.id, user_id=throwaway_user.id)
    db_session.refresh(store)

    assert store.status == "ready", f"expected ready, got {store.status}: {store.status_detail}"
    assert store.product_count > 0

    products = db_session.query(Product).filter(Product.store_id == store.id).all()
    assert len(products) > 0
    sample = products[0]
    assert sample.original_url.startswith("https://github.com/anthropics/")
    assert sample.raw_attributes["kind"] == "repo"
    assert sample.price is None
    assert isinstance(sample.raw_attributes["stars"], int)
