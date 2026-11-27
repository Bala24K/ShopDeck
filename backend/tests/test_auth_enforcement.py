"""
Authentication enforcement across the whole API.

Outside development (or with AUTH_REQUIRED=true) every endpoint that reads
or writes someone's data needs a valid token; there is no anonymous
default-user fallback. Endpoints that don't depend on the current user must
be on an explicit public list, so a new unprotected endpoint fails here.
"""
import uuid

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.security.auth import get_current_user_optional

# Endpoints deliberately reachable without a token, and why.
PUBLIC = {
    ("GET", "/"): "API banner",
    ("GET", "/metrics"): "Prometheus scrape (aggregate counters only; restrict at the network level)",
    ("GET", "/livez"): "liveness probe",
    ("GET", "/readyz"): "readiness probe",
    ("GET", "/health"): "health check",
    ("POST", "/auth/register"): "creating an account",
    ("POST", "/auth/login"): "signing in",
    ("GET", "/auth/config"): "tells the UI whether to show the sign-in screen",
    ("GET", "/discover/categories"): "category schemas (static, not user data)",
    ("GET", "/discover/categories/{key}"): "category schema (static)",
    ("POST", "/discover/interpret"): "parses query text; stores nothing",
    ("POST", "/discover/validate"): "validates a query structure; stores nothing",
    ("GET", "/discover/retailers"): "configured retailer list (shared)",
    ("GET", "/discover/listings/{listing_id}"): "shared retailer listing data, not user data",
    ("GET", "/discover/listings/{listing_id}/matches"): "shared product-match data",
    # Event streams can't send headers; they check ?access_token= themselves (tested below).
    ("GET", "/events/stream"): "SSE; token checked in the handler",
    ("GET", "/discover/search/{session_id}/events"): "SSE; token checked in the handler",
}


def _flat(routes):
    for r in routes:
        if type(r).__name__ == "_IncludedRouter":      # this FastAPI version nests included routers
            yield from _flat(r.original_router.routes)
        else:
            yield r


def _needs_user(dependant) -> bool:
    return any(d.call is get_current_user_optional or _needs_user(d) for d in dependant.dependencies)


def _api_routes():
    from app.main import app
    for r in _flat(app.routes):
        if isinstance(r, APIRoute):
            for method in sorted(r.methods - {"HEAD", "OPTIONS"}):
                yield method, r.path, r


@pytest.fixture
def enforced(monkeypatch):
    """Production-like settings on the shared settings object."""
    from app.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "app_env", "production")
    monkeypatch.setattr(s, "auth_required", False)   # production enforces regardless
    return s


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


def test_every_endpoint_is_either_protected_or_explicitly_public():
    unlisted = [(m, p) for m, p, r in _api_routes() if not _needs_user(r.dependant) and (m, p) not in PUBLIC]
    assert unlisted == [], f"endpoints without authentication that aren't on the public list: {unlisted}"
    stale = [k for k in PUBLIC if k not in {(m, p) for m, p, _ in _api_routes()}]
    assert stale == [], f"public list names endpoints that no longer exist: {stale}"


def _protected():
    return [(m, p) for m, p, r in _api_routes() if _needs_user(r.dependant)]


def test_the_deck_endpoints_are_among_the_protected_ones():
    protected = set(_protected())
    for key in [("GET", "/stores"), ("POST", "/stores"), ("DELETE", "/stores/{store_id}"), ("GET", "/products"),
                ("GET", "/search"), ("GET", "/saved-products"), ("POST", "/saved-products"), ("GET", "/alerts"),
                ("POST", "/alerts"), ("POST", "/products/ask"), ("POST", "/ask"), ("POST", "/discover/search"),
                ("GET", "/jobs"), ("POST", "/documents/ingest-text")]:
        assert key in protected, key


@pytest.mark.parametrize("method,path", _protected())
def test_without_a_token_every_protected_endpoint_is_401(enforced, client, method, path):
    url = path
    for part in [seg for seg in path.split("/") if seg.startswith("{")]:
        url = url.replace(part, str(uuid.uuid4()))
    resp = client.request(method, url, json={})
    assert resp.status_code == 401, f"{method} {path} -> {resp.status_code} {resp.text[:200]}"
    assert resp.headers.get("www-authenticate") == "Bearer"


def test_a_bad_token_is_401_not_the_default_user(client):
    resp = client.get("/stores", headers={"Authorization": "Bearer not-a-jwt"})
    assert resp.status_code == 401


def test_event_streams_need_a_token_when_enforced(enforced, client):
    assert client.get("/events/stream").status_code == 401
    assert client.get(f"/discover/search/{uuid.uuid4()}/events").status_code == 401
    assert client.get("/events/stream", params={"access_token": "garbage"}).status_code == 401


def test_auth_config_tells_the_ui_to_sign_in(enforced, client):
    assert client.get("/auth/config").json() == {"auth_required": True}


def test_development_without_auth_required_keeps_the_local_default_user(client, monkeypatch):
    from app.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "app_env", "development")
    monkeypatch.setattr(s, "auth_required", False)
    assert client.get("/auth/config").json() == {"auth_required": False}


# ------------------------------------------------------------------ with the database

@pytest.mark.db
def test_with_a_token_each_user_sees_only_their_own_deck(enforced, client):
    from app.database.session import SessionLocal
    from app.models.store import ConnectorType, Store, StoreStatus

    def account():
        body = client.post("/auth/register", json={"email": f"u-{uuid.uuid4()}@shopdeck.local", "password": "longpassword"}).json()
        return body["user_id"], {"Authorization": f"Bearer {body['access_token']}"}

    alice, alice_h = account()
    bob, bob_h = account()
    with SessionLocal() as s:
        s.add(Store(user_id=uuid.UUID(alice), name="Alice Shop", url="https://alice.example", domain="alice.example",
                    connector_type=ConnectorType.SHOPIFY_JSON, status=StoreStatus.READY))
        s.commit()

    assert client.get("/stores").status_code == 401                        # no anonymous fallback
    assert [x["name"] for x in client.get("/stores", headers=alice_h).json()] == ["Alice Shop"]
    assert client.get("/stores", headers=bob_h).json() == []
    assert client.get("/auth/me", headers=bob_h).json()["role"] == "user"
    assert client.get("/saved-products", headers=bob_h).status_code == 200
    assert client.get("/alerts", headers=bob_h).status_code == 200


@pytest.mark.db
def test_event_stream_accepts_a_valid_token(enforced):
    from app.api.events import _resolve_user_id
    from app.database.session import SessionLocal
    from app.models.user import User
    from app.security.auth import create_access_token

    with SessionLocal() as s:
        user = User(email=f"sse-{uuid.uuid4()}@shopdeck.local", role="user")
        s.add(user)
        s.commit()
        uid = user.id
    assert _resolve_user_id(create_access_token({"sub": str(uid), "role": "user"})) == uid
