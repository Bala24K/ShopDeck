"""
Ingestion write-path benchmark: original ORM path vs set-based bulk path.

What is measured: the store refresh *catalogue transaction* end to end —
refresh_store() with a connector that returns a pre-generated FetchResult,
so network time is excluded and the database write path is isolated. That
includes claim + progress commits, dedupe, embedding, upserts, variants,
tags, deactivation decision and the final commit.

Scenarios per size N:
  initial    empty store, N new products
  unchanged  same catalogue again (bulk path skips via content hash)
  changed    ~10% of products changed

Metrics: wall time, products/s, SQL statements executed, peak RSS growth of
the process (the same code path the worker runs).

    TEST_DATABASE_URL=... python bench/ingest_bench.py --sizes 1000 10000 100000 --orm-max 10000
"""
from __future__ import annotations

import argparse
import time
import uuid

from common import PeakRSS, count_statements, environment, prepare_database, save


def run(sizes: list[int], orm_max: int, repeats: int) -> dict:
    prepare_database(reset=True)
    from fixtures import generate

    from app.database.session import SessionLocal
    from app.models.store import ConnectorType, Store, StoreStatus
    from app.models.user import User
    from app.parsers.base import FetchResult
    from app.services import store_service

    store_service.settings.max_products_per_store = max(sizes) + 1
    results = []

    # Untimed warm-up: first connections, vectorizer initialisation, plan caching.
    with SessionLocal() as s:
        user = User(email=f"warmup-{uuid.uuid4()}@shopdeck.local")
        s.add(user)
        s.commit()
        store = Store(user_id=user.id, name="warmup", url="https://shop.example", domain="warmup.example",
                      connector_type=ConnectorType.SHOPIFY_JSON, status=StoreStatus.PENDING)
        s.add(store)
        s.commit()
        warm = generate(200, seed=7)

        class Warm:
            def fetch_products(self, *, limit):
                return FetchResult(products=warm, complete=True)
        store_service.build_connector = lambda *a, **k: Warm()
        for path in ("bulk", "orm"):
            store_service.settings.ingest_write_path = path
            store_service.refresh_store(s, store_id=store.id, user_id=user.id)

    for n in sizes:
        catalogues = {1: generate(n, version=1), 2: generate(n, version=2)}
        for path in ("bulk", "orm"):
            if path == "orm" and n > orm_max:
                results.append({"n": n, "path": path, "skipped": f"ORM path not run above {orm_max} products (see README)"})
                continue
            for rep in range(repeats):
                store_service.settings.ingest_write_path = path
                with SessionLocal() as s:
                    user = User(email=f"bench-{uuid.uuid4()}@shopdeck.local")
                    s.add(user)
                    s.commit()
                    store = Store(user_id=user.id, name=f"bench-{n}-{path}", url="https://shop.example", domain=f"{uuid.uuid4()}.example",
                                  connector_type=ConnectorType.SHOPIFY_JSON, status=StoreStatus.PENDING)
                    s.add(store)
                    s.commit()
                    store_id, user_id = store.id, user.id

                for scenario, version in (("initial", 1), ("unchanged", 1), ("changed", 2)):
                    products = catalogues[version]

                    class Fake:
                        def fetch_products(self, *, limit, _p=products):
                            return FetchResult(products=_p, complete=True)
                    store_service.build_connector = lambda *a, **k: Fake()

                    with SessionLocal() as s, count_statements() as stmts, PeakRSS() as mem:
                        started = time.perf_counter()
                        refresh = store_service.refresh_store(s, store_id=store_id, user_id=user_id)
                        elapsed = time.perf_counter() - started
                    assert refresh.result.value == "success", refresh.error_message
                    diag = refresh.diagnostics or {}
                    row = {
                        "n": n, "path": path, "scenario": scenario, "repeat": rep,
                        "seconds": round(elapsed, 3),
                        "products_per_second": round(n / elapsed, 1),
                        "sql_statements": stmts["n"],
                        "peak_rss_growth_mb": mem.delta_mb,
                        "products_changed": diag.get("products_changed"),
                        "products_unchanged": diag.get("products_unchanged"),
                    }
                    results.append(row)
                    print(row, flush=True)
    return {"benchmark": "ingest_write_path", "environment": environment(), "config": {
        "sizes": sizes, "orm_max": orm_max, "repeats": repeats,
        "ingest_batch_size": store_service.settings.ingest_batch_size,
        "embedding": "hashing vectorizer, 256-d (in-process)",
    }, "results": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 10000, 100000])
    parser.add_argument("--orm-max", type=int, default=10000)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args()
    print(save("ingest", run(args.sizes, args.orm_max, args.repeats)))
