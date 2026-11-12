"""
Migration upgrade tests, run against the isolated test database only.

Each test rebuilds the schema from scratch at a chosen revision; the fixture
returns the database to `head` afterwards so later tests see the normal schema.

History note: 8fc555def9db is shared (pushed) history and is left exactly as
committed. It adds users.role NOT NULL without a default, so a database that
predates it AND has user rows cannot pass through it; the forward migration
b5d1c3a8e2f0 adds the default, and the pre-v2 path uses the documented
offline-SQL workaround tested below.
"""
import uuid
from datetime import datetime

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

pytestmark = pytest.mark.db

PRE_V2 = "957793f46b13"           # last revision before users.role existed
V2 = "8fc555def9db"               # adds users.role (no default), documents, chunks, jobs


@pytest.fixture
def migrations(migration_runner):
    yield migration_runner
    migration_runner.reset_schema()
    migration_runner.upgrade("head")


def _columns(engine, table):
    return {c["name"]: c for c in inspect(engine).get_columns(table)}


def _seed_catalogue(conn, *, with_role: bool):
    user_id, store_id = uuid.uuid4(), uuid.uuid4()
    now = datetime.utcnow()
    if with_role:
        conn.execute(text("INSERT INTO users (id, email, role, created_at) VALUES (:id, 'legacy@shopdeck.local', 'user', :now)"),
                     {"id": user_id, "now": now})
    else:
        conn.execute(text("INSERT INTO users (id, email, created_at) VALUES (:id, 'legacy@shopdeck.local', :now)"),
                     {"id": user_id, "now": now})
    conn.execute(text(
        "INSERT INTO stores (id, user_id, name, url, domain, connector_type, status, product_count, created_at, last_refresh_succeeded_at) "
        "VALUES (:id, :uid, 'Legacy', 'https://legacy.example', 'legacy.example', 'SHOPIFY_JSON', 'READY', 3, :now, :now)"),
        {"id": store_id, "uid": user_id, "now": now})
    for sid, active in (("p1", True), ("p2", True), ("p3", True), ("gone", False)):
        conn.execute(text(
            "INSERT INTO products (id, store_id, source_id, name, images, original_url, availability, is_active, first_seen, last_seen, last_updated) "
            "VALUES (:id, :store, :sid, :name, '{}', 'https://legacy.example/p', 'in_stock', :active, :now, :now, :now)"),
            {"id": uuid.uuid4(), "store": store_id, "sid": sid, "name": f"Legacy {sid}", "active": active, "now": now})
    for result in ("SUCCESS", "FAILED"):
        conn.execute(text(
            "INSERT INTO store_refreshes (id, store_id, started_at, finished_at, result, products_found, products_updated) "
            "VALUES (:id, :sid, :now, :now, :result, 3, 3)"),
            {"id": uuid.uuid4(), "sid": store_id, "now": now, "result": result})
    return user_id, store_id


def _assert_catalogue_preserved(engine, user_id, store_id):
    with engine.connect() as conn:
        assert conn.execute(text("SELECT role FROM users WHERE id = :id"), {"id": user_id}).scalar_one() == "user"
        products = conn.execute(text(
            "SELECT source_id, is_active, last_seen_run_id FROM products WHERE store_id = :s ORDER BY source_id"),
            {"s": store_id}).all()
        assert [(p.source_id, p.is_active, p.last_seen_run_id) for p in products] == [
            ("gone", False, None), ("p1", True, None), ("p2", True, None), ("p3", True, None)]
        history = conn.execute(text(
            "SELECT result::text, fetch_complete, diagnostics FROM store_refreshes WHERE store_id = :s"), {"s": store_id}).all()
        assert sorted(tuple(h) for h in history) == [("FAILED", None, None), ("SUCCESS", None, None)]
        assert conn.execute(text("SELECT current_refresh_id, status::text FROM stores WHERE id = :s"),
                            {"s": store_id}).one() == (None, "READY")


def test_fresh_database_upgrades_to_head(migrations):
    migrations.reset_schema()
    migrations.upgrade("head")
    engine = migrations.engine

    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == migrations.head()
        labels = conn.execute(text("SELECT unnest(enum_range(NULL::refreshresult))::text")).scalars().all()
    assert "SKIPPED" in labels
    assert "last_seen_run_id" in _columns(engine, "products")
    assert "current_refresh_id" in _columns(engine, "stores")
    assert {"fetch_complete", "products_deactivated", "diagnostics", "job_id"} <= set(_columns(engine, "store_refreshes"))
    assert {"attempts", "max_attempts", "run_after", "locked_by", "lease_expires_at", "last_error", "idempotency_key"} <= set(_columns(engine, "jobs"))
    assert "user" in str(_columns(engine, "users")["role"]["default"])


def test_upgrade_of_a_populated_v2_database(migrations, monkeypatch):
    """The realistic path: an existing v2 deployment (at 8fc555def9db) with
    stores, products, refresh history, documents and in-flight legacy jobs."""
    migrations.reset_schema()
    migrations.upgrade(V2)
    with migrations.engine.begin() as conn:
        user_id, store_id = _seed_catalogue(conn, with_role=True)
        stale_job, done_job = uuid.uuid4(), uuid.uuid4()
        for jid, status in ((stale_job, "processing"), (done_job, "completed")):
            conn.execute(text(
                "INSERT INTO jobs (id, user_id, job_type, status, progress, created_at, updated_at) "
                "VALUES (:id, :uid, 'document_ingestion', :status, 40, now(), now())"), {"id": jid, "uid": user_id, "status": status})

    migrations.upgrade("head")

    _assert_catalogue_preserved(migrations.engine, user_id, store_id)
    with migrations.engine.connect() as conn:
        jobs = dict(conn.execute(text("SELECT id, status FROM jobs")).all())
        # In-flight jobs of the old in-process runner can't be resumed (no payload) -> failed, not silently re-run.
        assert jobs == {stale_job: "failed", done_job: "completed"}

    # The refresh logic works on migrated legacy rows (last_seen_run_id IS NULL).
    from app.database.session import SessionLocal
    from app.models.store import RefreshResult
    from app.parsers.base import FetchResult, NormalizedProduct
    from app.services import store_service

    class Fake:
        def fetch_products(self, *, limit):
            return FetchResult(products=[NormalizedProduct(source_id=s, name=s, price=1.0, currency=None,
                                                           product_url="https://legacy.example/p") for s in ("p1", "p2")],
                               complete=True)
    monkeypatch.setattr(store_service, "build_connector", lambda *a, **k: Fake())
    with SessionLocal() as session:
        run = store_service.refresh_store(session, store_id=store_id, user_id=user_id)
        assert run.result == RefreshResult.SUCCESS and run.products_deactivated == 1
    with migrations.engine.connect() as conn:
        active = conn.execute(text("SELECT source_id FROM products WHERE store_id = :s AND is_active ORDER BY source_id"),
                              {"s": store_id}).scalars().all()
    assert active == ["p1", "p2"]


def test_role_server_default_comes_from_the_forward_migration(migrations):
    migrations.reset_schema()
    migrations.upgrade(V2)  # original history: role has no default here
    assert _columns(migrations.engine, "users")["role"]["default"] is None
    with pytest.raises(IntegrityError):
        with migrations.engine.begin() as conn:
            conn.execute(text("INSERT INTO users (id, email, created_at) VALUES (:id, 'x@shopdeck.local', now())"), {"id": uuid.uuid4()})

    migrations.upgrade("head")

    with migrations.engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, email, created_at) VALUES (:id, 'late@shopdeck.local', now())"), {"id": uuid.uuid4()})
        assert conn.execute(text("SELECT role FROM users WHERE email = 'late@shopdeck.local'")).scalar_one() == "user"


def test_pre_v2_database_with_users_needs_the_documented_workaround(migrations):
    migrations.reset_schema()
    migrations.upgrade(PRE_V2)
    with migrations.engine.begin() as conn:
        user_id, store_id = _seed_catalogue(conn, with_role=False)

    # Known limitation of shared history: the original migration can't add a
    # NOT NULL column without a default to a non-empty users table.
    with pytest.raises(Exception) as excinfo:
        migrations.upgrade(V2)
    assert "role" in str(excinfo.value) and "null" in str(excinfo.value).lower()

    # Documented workaround (README, "Upgrading a pre-v2 database"):
    # generate the step's SQL offline, add DEFAULT 'user' to the role column, apply, continue.
    sql = migrations.offline_sql(f"{PRE_V2}:{V2}")
    original = "ALTER TABLE users ADD COLUMN role VARCHAR(50) NOT NULL;"
    assert sql.count(original) == 1, "offline SQL changed shape; update the README workaround"
    patched = sql.replace(original, "ALTER TABLE users ADD COLUMN role VARCHAR(50) NOT NULL DEFAULT 'user';")
    raw = migrations.engine.raw_connection()
    try:
        raw.autocommit = True
        raw.cursor().execute(patched)
    finally:
        raw.close()

    migrations.upgrade("head")
    _assert_catalogue_preserved(migrations.engine, user_id, store_id)


def test_new_migrations_downgrade_and_reupgrade(migrations):
    migrations.reset_schema()
    migrations.upgrade("head")
    migrations.downgrade(V2)
    assert "last_seen_run_id" not in _columns(migrations.engine, "products")
    assert "current_refresh_id" not in _columns(migrations.engine, "stores")
    assert "attempts" not in _columns(migrations.engine, "jobs")
    migrations.upgrade("head")
    assert "last_seen_run_id" in _columns(migrations.engine, "products")
    assert "attempts" in _columns(migrations.engine, "jobs")

