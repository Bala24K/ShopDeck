"""
Platform concerns: auth hardening, startup security checks, CORS, request
ids, health/readiness, metrics, structured logs, and the SSE event stream.
"""
import io
import json
import logging
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.database.session import SessionLocal
from app.security.startup import InsecureConfigurationError, auth_enforced, validate_security_settings


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


# ---------------------------------------------------------------- unit (no DB)

def test_production_refuses_the_default_or_a_short_jwt_secret():
    with pytest.raises(InsecureConfigurationError):
        validate_security_settings(Settings(app_env="production"))
    with pytest.raises(InsecureConfigurationError):
        validate_security_settings(Settings(app_env="production", jwt_secret_key="short"))
    validate_security_settings(Settings(app_env="production", jwt_secret_key="x" * 48))
    validate_security_settings(Settings(app_env="development"))  # dev default allowed


def test_admin_is_never_self_assignable_even_if_configured():
    # The anonymous default-user fallback exists only in development with AUTH_REQUIRED off
    assert auth_enforced(Settings(app_env="development", auth_required=False)) is False
    assert auth_enforced(Settings(app_env="development", auth_required=True)) is True
    assert auth_enforced(Settings(app_env="production", auth_required=False, jwt_secret_key="x" * 48)) is True
    assert auth_enforced(Settings(app_env="staging")) is True


def test_json_log_lines_carry_the_request_id():
    from app.observability.logging import JsonFormatter, request_id_var

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    log = logging.getLogger("test.json")
    log.addHandler(handler)
    log.propagate = False
    token = request_id_var.set("req-123")
    try:
        log.warning("hello %s", "world", extra={"job_id": "j-1"})
    finally:
        request_id_var.reset(token)
        log.removeHandler(handler)
    record = json.loads(stream.getvalue())
    assert record["message"] == "hello world" and record["request_id"] == "req-123" and record["job_id"] == "j-1"
    assert record["level"] == "WARNING" and "ts" in record


def test_cors_allows_configured_origins_only(client):
    ok = client.options("/livez", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    evil = client.options("/livez", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in evil.headers


def test_request_id_is_echoed_or_generated(client):
    assert client.get("/livez", headers={"X-Request-ID": "abc-123"}).headers["x-request-id"] == "abc-123"
    assert len(client.get("/livez").headers["x-request-id"]) == 32


# ---------------------------------------------------------------- DB-backed

@pytest.mark.db
def test_self_registration_cannot_create_an_admin(client):
    resp = client.post("/auth/register", json={"email": f"x-{uuid.uuid4()}@shopdeck.local", "password": "longpassword", "role": "admin"})
    assert resp.status_code == 403
    ok = client.post("/auth/register", json={"email": f"y-{uuid.uuid4()}@shopdeck.local", "password": "longpassword"})
    assert ok.status_code == 200 and ok.json()["role"] == "user"


@pytest.mark.db
@pytest.mark.parametrize("role", ["admin", "researcher", "ADMIN", "superuser", ""])
def test_registration_always_creates_a_plain_user(client, role):
    from app.models.user import User

    email = f"r-{uuid.uuid4()}@shopdeck.local"
    resp = client.post("/auth/register", json={"email": email, "password": "longpassword", "role": role})
    assert resp.status_code == 403, resp.text
    with SessionLocal() as s:
        assert s.query(User).filter(User.email == email).count() == 0     # nothing created
    ok = client.post("/auth/register", json={"email": email, "password": "longpassword", "role": "user"})
    assert ok.status_code == 200 and ok.json()["role"] == "user"
    from app.security.auth import decode_access_token
    assert decode_access_token(ok.json()["access_token"])["role"] == "user"


@pytest.mark.db
def test_readyz_checks_database_and_schema_head(client):
    resp = client.get("/readyz")
    assert resp.status_code == 200, resp.json()
    body = resp.json()
    assert body["checks"]["database"] == "ok" and body["checks"]["schema"]["current"] == body["checks"]["schema"]["expected"]

    with SessionLocal() as s:
        head = s.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        s.execute(text("UPDATE alembic_version SET version_num = 'stale'"))
        s.commit()
    try:
        assert client.get("/readyz").status_code == 503  # half-migrated database is not ready
        assert client.get("/livez").status_code == 200   # but the process is alive
    finally:
        with SessionLocal() as s:
            s.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": head})
            s.commit()


@pytest.mark.db
def test_metrics_expose_http_queue_and_pool_series(client):
    client.get("/livez")
    client.get("/search", params={"q": "anything"})
    body = client.get("/metrics").text
    for series in (
        "shopdeck_http_request_duration_seconds_bucket",
        'route="/search"',
        "shopdeck_search_duration_seconds_count",
        "shopdeck_jobs_queue_depth",
        "shopdeck_jobs_oldest_due_age_seconds",
        "shopdeck_db_pool_connections",
        "shopdeck_workers_alive",
    ):
        assert series in body, series


@pytest.mark.db
def test_sse_stream_emits_job_store_and_queue_events_and_resumes(client, monkeypatch):
    from app.api import events
    from app.jobs import queue
    from app.models.store import ConnectorType, Store, StoreStatus
    from app.services.current_user import get_or_create_default_user

    monkeypatch.setattr(events, "STREAM_SECONDS", 2)
    monkeypatch.setattr(events, "POLL_SECONDS", 0.2)
    with SessionLocal() as s:
        owner = get_or_create_default_user(s)
        s.add(Store(user_id=owner.id, name="Live", url="https://live.example", domain="live.example",
                    connector_type=ConnectorType.SHOPIFY_JSON, status=StoreStatus.PARSING))
        s.commit()
        job, _ = queue.enqueue(s, job_type="store_refresh", user_id=owner.id, payload={"store_id": str(uuid.uuid4())})
        job_id = str(job.id)

    def read(headers=None):
        events_seen, last_id = [], None
        with client.stream("GET", "/events/stream", headers=headers or {}) as resp:
            assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
            current = {}
            for line in resp.iter_lines():
                if line.startswith("event: "):
                    current = {"event": line[7:]}
                elif line.startswith("id: "):
                    last_id = line[4:]
                elif line.startswith("data: ") and current:
                    current["data"] = json.loads(line[6:])
                    events_seen.append(current)
                    current = {}
        return events_seen, last_id

    seen, last_id = read()
    kinds = {e["event"] for e in seen}
    assert {"job", "store", "queue"} <= kinds
    assert any(e["event"] == "job" and e["data"]["id"] == job_id for e in seen)
    assert any(e["event"] == "store" and e["data"]["status"] == "parsing" for e in seen)

    # Reconnecting with Last-Event-ID does not replay jobs that haven't changed since.
    again, _ = read({"Last-Event-ID": last_id})
    assert not any(e["event"] == "job" and e["data"]["id"] == job_id for e in again)


@pytest.mark.db
def test_a_url_that_is_not_a_store_is_rejected_without_using_a_deck_slot(client):
    before = client.get("/stores").json()
    resp = client.post("/stores", json={"url": "http://127.0.0.1:8898"})  # nothing listening
    assert resp.status_code == 422 and "no supported store format" in resp.json()["detail"]
    assert client.get("/stores").json() == before  # no "Failed" card left behind


@pytest.mark.db
def test_default_user_creation_is_safe_under_concurrent_first_requests():
    """Regression (found by Playwright): parallel first requests raced to create
    the default user and one failed with a unique violation."""
    import threading

    from app.services.current_user import get_or_create_default_user

    barrier, ids, errors = threading.Barrier(8), [], []

    def first_request():
        try:
            barrier.wait(timeout=10)
            with SessionLocal() as s:
                ids.append(get_or_create_default_user(s).id)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=first_request) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert errors == [] and len(set(ids)) == 1 and len(ids) == 8
