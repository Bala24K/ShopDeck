"""
Backend stack for the Playwright end-to-end tests: API + worker + a mock
Shopify storefront, against the ISOLATED test database only.

    TEST_DATABASE_URL=postgresql+psycopg2://shopdeck_test:shopdeck_test@127.0.0.1:55432/shopdeck_test \
        python scripts/e2e_stack.py

Uses the same safety rules as the pytest suite (tests/conftest.py): an
explicit TEST_DATABASE_URL, a `_test` database that is not the dev database,
and the `shopdeck-disposable-test-db` marker — then wipes and re-migrates it.
"""
from __future__ import annotations

import os
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

API_PORT = int(os.environ.get("E2E_API_PORT", "8765"))
STORE_PORT = int(os.environ.get("E2E_STORE_PORT", "8899"))
DISCOVERY_STORE_PORT = int(os.environ.get("E2E_DISCOVERY_STORE_PORT", "8897"))
FRONTEND_ORIGIN = os.environ.get("E2E_FRONTEND_ORIGIN", "http://127.0.0.1:5179")


def main() -> None:
    if not os.environ.get("TEST_DATABASE_URL"):
        raise SystemExit("TEST_DATABASE_URL is required (see README: Tests)")
    os.environ.setdefault("CORS_ORIGINS", FRONTEND_ORIGIN)
    os.environ.setdefault("FRONTEND_ORIGIN", FRONTEND_ORIGIN)
    os.environ.setdefault("LOG_FORMAT", "text")

    # Importing conftest validates TEST_DATABASE_URL and points DATABASE_URL at it
    # BEFORE any app module builds its engine.
    from tests import conftest  # noqa: F401
    from sqlalchemy import create_engine

    engine = create_engine(conftest.TEST_DATABASE_URL)
    runner = conftest.MigrationRunner(engine)
    runner.reset_schema()
    runner.upgrade("head")
    engine.dispose()

    from tests.mock_store_server import MockStoreHandler

    store = ThreadingHTTPServer(("127.0.0.1", STORE_PORT), MockStoreHandler)
    threading.Thread(target=store.serve_forever, daemon=True, name="mock-store").start()

    # Discovery: a mock Shopify storefront registered as a live retailer, clearly
    # named as a mock so its fixture products can't pass for retailer data.
    from tests.mock_discovery_store import MockDiscoveryStoreHandler
    discovery_store = ThreadingHTTPServer(("127.0.0.1", DISCOVERY_STORE_PORT), MockDiscoveryStoreHandler)
    threading.Thread(target=discovery_store.serve_forever, daemon=True, name="mock-discovery-store").start()
    from app.database.session import SessionLocal
    from app.discovery.search import ensure_categories
    from app.models.discovery import Retailer
    with SessionLocal() as s:
        ensure_categories(s)
        s.add(Retailer(key="e2e-mock", name="E2E mock storefront", connector_type="shopify",
                       base_url=f"http://127.0.0.1:{DISCOVERY_STORE_PORT}", region="IN", currency="INR", categories=[],
                       status="live", policy={"search_mode": "predictive"},
                       access_check={"allowed": True, "robots": "mock", "paths": {}}))
        s.commit()

    from app.jobs.worker import Worker

    worker = Worker(poll_interval=0.3, heartbeat_seconds=1)
    threading.Thread(target=worker.run_forever, daemon=True, name="worker").start()

    import uvicorn

    print(f"e2e stack: API http://127.0.0.1:{API_PORT}  store http://127.0.0.1:{STORE_PORT}", flush=True)
    try:
        uvicorn.run("app.main:app", host="127.0.0.1", port=API_PORT, log_level="warning")
    finally:
        worker.stop_event.set()
        store.shutdown()


if __name__ == "__main__":
    main()
