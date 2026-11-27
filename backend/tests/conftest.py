"""
Test-suite database isolation.

Why this file exists: before it, every database test opened
`SessionLocal()` against whatever `DATABASE_URL` resolved to — normally the
developer's own database from backend/.env — and wrote/deleted rows there.

The rules enforced here:

1. Database tests need an explicit `TEST_DATABASE_URL`. There is no
   fallback to `DATABASE_URL` or `.env`.
2. That URL is validated *before any app module is imported* (the app's
   engine is built at import time from `DATABASE_URL`):
     - PostgreSQL only,
     - database name must end in `_test`,
     - host must be local unless SHOPDECK_ALLOW_NONLOCAL_TEST_DB=1,
     - it must not point at the same host/port/database as the dev URL
       (process `DATABASE_URL` or backend/.env) or the app's built-in default.
   Then `DATABASE_URL` is overridden with it for the whole process, so app
   code under test can only reach the test database.
3. Without `TEST_DATABASE_URL`, `DATABASE_URL` is pointed at an unroutable
   sentinel, so a unit test that accidentally touches the DB fails loudly
   instead of reaching a real database.
4. Before resetting the schema, running migrations or truncating, the live
   database must report a name ending in `_test` *and* carry the
   `shopdeck-disposable-test-db` comment (set by
   tests/db/init/01_mark_disposable.sql in docker-compose.test.yml). A
   correctly-named database somebody created by hand is still not wiped.

Isolation strategy: the code under test opens its own sessions, commits,
and (in the concurrency tests) runs on several threads, so wrapping each
test in a rolled-back outer transaction can't work. Instead the schema is
rebuilt from migrations once per run and every table is truncated after
each `db`-marked test.

Setup:
    docker compose -f docker-compose.test.yml up -d --wait
    export TEST_DATABASE_URL=postgresql+psycopg2://shopdeck_test:shopdeck_test@127.0.0.1:55432/shopdeck_test
    pytest                 # everything
    pytest -m "not db"     # unit tests only, no database needed
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
DISPOSABLE_MARKER = "shopdeck-disposable-test-db"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
APP_DEFAULT_DATABASE_URL = "postgresql+psycopg2://postgres:shopdeck@localhost:5432/shopdeck"
# Port 9 (discard) on loopback: connection attempts fail immediately.
UNCONFIGURED_SENTINEL_URL = "postgresql+psycopg2://no-test-database-configured@127.0.0.1:9/refuse_to_connect_test"


class UnsafeTestDatabaseError(RuntimeError):
    pass


def _read_dotenv_database_url() -> str | None:
    env_file = BACKEND_DIR / ".env"
    if not env_file.exists():
        return None
    for line in env_file.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.strip().upper() == "DATABASE_URL":
            return value.strip().strip('"').strip("'")
    return None


def _server_identity(url) -> tuple[str, int, str]:
    host = (url.host or "localhost").lower()
    if host in LOCAL_HOSTS:
        host = "<local>"
    return host, url.port or 5432, (url.database or "")


def assert_safe_test_database_url(test_url: str, *, forbidden_urls: list[str]) -> None:
    from sqlalchemy.engine import make_url

    try:
        url = make_url(test_url)
    except Exception as exc:  # noqa: BLE001
        raise UnsafeTestDatabaseError(f"TEST_DATABASE_URL is not a valid database URL: {exc}") from exc

    problems = []
    if not url.drivername.startswith("postgresql"):
        problems.append(f"driver must be postgresql, got {url.drivername!r}")
    if not (url.database or "").endswith("_test"):
        problems.append(f"database name must end with '_test', got {url.database!r}")
    if (url.host or "localhost").lower() not in LOCAL_HOSTS and os.environ.get("SHOPDECK_ALLOW_NONLOCAL_TEST_DB") != "1":
        problems.append(f"host {url.host!r} is not local (set SHOPDECK_ALLOW_NONLOCAL_TEST_DB=1 to allow)")
    for other in forbidden_urls:
        try:
            if _server_identity(make_url(other)) == _server_identity(url):
                problems.append("it points at the same host/port/database as the development DATABASE_URL")
                break
        except Exception:  # noqa: BLE001 - an unparsable dev URL can't collide
            continue
    if problems:
        raise UnsafeTestDatabaseError("Refusing to use TEST_DATABASE_URL: " + "; ".join(problems))


TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL") or None
_forbidden = [u for u in (os.environ.get("DATABASE_URL"), _read_dotenv_database_url(), APP_DEFAULT_DATABASE_URL) if u]

# Test-process defaults for outbound HTTP (each has dedicated tests that turn it back on):
#  - local mock stores live on 127.0.0.1, which the SSRF guard blocks by design;
#  - retry backoff and per-host rate limiting would only slow the suite down.
os.environ.setdefault("ALLOW_PRIVATE_NETWORK_FETCH", "true")
os.environ.setdefault("HTTP_RETRY_BASE_SECONDS", "0")
os.environ.setdefault("HTTP_RATE_LIMIT_PER_HOST", "0")

# The suite never calls a real LLM, whatever backend/.env says (a developer's
# LLM_PROVIDER=gemini must not spend their quota or make tests depend on the
# network). The opt-in live check is tests/test_llm_live.py (LIVE_LLM_TESTS=1),
# which builds its provider explicitly.
os.environ["LLM_PROVIDER"] = "mock"
os.environ["DISCOVERY_QUERY_ASSISTANT"] = "none"
os.environ["GEMINI_API_KEY"] = ""      # and no real keys reach ordinary tests
os.environ["OPENAI_API_KEY"] = ""

if TEST_DATABASE_URL:
    assert_safe_test_database_url(TEST_DATABASE_URL, forbidden_urls=_forbidden)
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
else:
    os.environ["DATABASE_URL"] = UNCONFIGURED_SENTINEL_URL


# --- live-database helpers ---------------------------------------------------

def _verify_disposable(engine) -> None:
    from sqlalchemy import text

    with engine.connect() as conn:
        name, comment = conn.execute(text(
            "SELECT current_database(), shobj_description(oid, 'pg_database') "
            "FROM pg_database WHERE datname = current_database()"
        )).one()
    if not name.endswith("_test") or comment != DISPOSABLE_MARKER:
        raise UnsafeTestDatabaseError(
            f"Database {name!r} is not marked disposable (comment={comment!r}); refusing to modify it. "
            "Use docker-compose.test.yml, or run: COMMENT ON DATABASE <name> IS 'shopdeck-disposable-test-db';"
        )


def _alembic_config(output_buffer=None):
    from alembic.config import Config

    # No ini file on purpose: alembic/env.py then skips logging.fileConfig(),
    # which would otherwise disable pytest's loggers.
    cfg = Config(output_buffer=output_buffer)
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    return cfg


class MigrationRunner:
    """Schema control for the verified test database only."""

    def __init__(self, engine):
        self.engine = engine

    def _guard(self) -> None:
        from app.config import get_settings

        # env.py takes its URL from app settings; make sure that is the test DB.
        if get_settings().database_url != TEST_DATABASE_URL:
            raise UnsafeTestDatabaseError("App settings do not point at TEST_DATABASE_URL; refusing to migrate")
        _verify_disposable(self.engine)

    def reset_schema(self) -> None:
        from sqlalchemy import text

        self._guard()
        with self.engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE"))
            conn.execute(text("CREATE SCHEMA public"))

    def upgrade(self, revision: str = "head") -> None:
        from alembic import command

        self._guard()
        command.upgrade(_alembic_config(), revision)

    def downgrade(self, revision: str) -> None:
        from alembic import command

        self._guard()
        command.downgrade(_alembic_config(), revision)

    def offline_sql(self, revision_range: str) -> str:
        """`alembic upgrade <range> --sql`: generates SQL, touches no database."""
        import io

        from alembic import command

        buffer = io.StringIO()
        command.upgrade(_alembic_config(buffer), revision_range, sql=True)
        return buffer.getvalue()

    def head(self) -> str:
        from alembic.script import ScriptDirectory

        return ScriptDirectory.from_config(_alembic_config()).get_current_head()

    def truncate_all(self) -> None:
        from sqlalchemy import text

        self._guard()
        with self.engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '10s'"))
            tables = conn.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
            )).scalars().all()
            if tables:
                conn.execute(text("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " RESTART IDENTITY CASCADE"))


def pytest_report_header(config):
    if TEST_DATABASE_URL:
        from sqlalchemy.engine import make_url
        return f"test database: {make_url(TEST_DATABASE_URL).render_as_string(hide_password=True)}"
    return "test database: NOT CONFIGURED (db-marked tests will error; set TEST_DATABASE_URL)"


@pytest.fixture(scope="session")
def migration_runner():
    if not TEST_DATABASE_URL:
        pytest.fail(
            "This test needs the isolated test database. Start it with "
            "`docker compose -f docker-compose.test.yml up -d --wait`, set TEST_DATABASE_URL, "
            "or deselect database tests with -m 'not db'.",
            pytrace=False,
        )
    from sqlalchemy import create_engine

    engine = create_engine(TEST_DATABASE_URL, pool_pre_ping=True)
    runner = MigrationRunner(engine)
    runner.reset_schema()   # rebuild from migrations: tests run against the real migration history
    runner.upgrade("head")
    yield runner
    engine.dispose()


@pytest.fixture(autouse=True)
def _reset_host_budgets():
    """Per-host rate-limit buckets and Retry-After cool-downs are process-wide;
    one test's 429 must not cool a host down for the next test."""
    yield
    from app.parsers import http as http_mod
    with http_mod._budgets_lock:
        http_mod._budgets.clear()


@pytest.fixture(autouse=True)
def _database_isolation(request):
    if request.node.get_closest_marker("db") is None:
        yield
        return
    runner = request.getfixturevalue("migration_runner")
    yield
    runner.truncate_all()
