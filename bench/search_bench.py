"""
Search latency and query plans at 10k and 100k products.

For each size: bulk-ingest a deterministic catalogue, ANALYZE, then
  * hybrid product search (search_products, limit=40) over a fixed query set,
    several rounds after one discarded warm-up round -> p50/p95/p99;
  * catalogue keyset pagination: first page and a deep page (page 50);
  * EXPLAIN (ANALYZE, BUFFERS) of the exact SQL used by the lexical arm, the
    semantic arm, and the catalogue first page, recording which indexes the
    planner actually used.

Latency here is service-level (Python + SQL in-process, no HTTP). The
concurrent HTTP load test is load_test.py.

    TEST_DATABASE_URL=... python bench/search_bench.py --sizes 10000 100000 --rounds 5
"""
from __future__ import annotations

import argparse
import re
import time
import uuid

from common import environment, percentile, prepare_database, save


def explain(session, sql, params) -> dict:
    """EXPLAIN (ANALYZE, BUFFERS) of a text() statement with params, or of a
    SQLAlchemy Select exactly as the application compiles it."""
    from sqlalchemy import text
    from sqlalchemy.dialects import postgresql
    import sqlalchemy.dialects.postgresql.psycopg2  # noqa: F401

    session.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))
    if hasattr(sql, "selected_columns"):
        # Compile with the real dialect (psycopg2 placeholders) and hand the
        # string straight to the driver, so the plan is for the exact SQL.
        compiled = sql.compile(dialect=postgresql.psycopg2.dialect())
        rows = [r[0] for r in session.connection().exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS) " + str(compiled), compiled.params)]
    else:
        rows = session.execute(text("EXPLAIN (ANALYZE, BUFFERS) " + str(sql)), params).scalars().all()
    plan = "\n".join(rows)
    session.rollback()
    return {
        "indexes_used": sorted(set(re.findall(r"(?:Index Scan|Index Only Scan|Bitmap Index Scan)(?: Backward)? (?:using|on) (\w+)", plan))),
        "seq_scans": sorted(set(re.findall(r"Seq Scan on (\w+)", plan))),
        "execution_ms": float(m.group(1)) if (m := re.search(r"Execution Time: ([\d.]+) ms", plan)) else None,
        "plan": plan,
    }


def catalogue_plans(session, owner_id) -> dict:
    """Plans of the exact statements GET /products builds (app/api/products.py)."""
    from app.api.products import catalogue_filters, catalogue_statements
    from app.models.product import Product

    filters = catalogue_filters(user_id=owner_id)
    middle = session.query(Product.name, Product.id).filter(Product.is_active).order_by(Product.name, Product.id).offset(50_000 if session.query(Product).count() > 60_000 else 5_000).limit(1).one()
    session.rollback()
    cases = {
        "catalogue_name_asc_first_page": dict(sort="name", descending=False, cursor_value=None, cursor_id=None),
        "catalogue_name_asc_deep_page": dict(sort="name", descending=False, cursor_value=middle.name, cursor_id=middle.id),
        "catalogue_price_desc_first_page": dict(sort="price", descending=True, cursor_value=None, cursor_id=None),
        "catalogue_updated_desc_first_page": dict(sort="updated", descending=True, cursor_value=None, cursor_id=None),
    }
    return {name: explain(session, catalogue_statements(filters, limit=201, null_tail=False, **kw), {}) for name, kw in cases.items()}


def run(sizes: list[int], rounds: int) -> dict:
    prepare_database(reset=True)
    from fastapi.testclient import TestClient
    from fixtures import QUERIES, generate
    from sqlalchemy import text

    from app.database.session import SessionLocal
    from app.main import app
    from app.models.store import ConnectorType, Store, StoreStatus
    from app.parsers.base import FetchResult
    from app.search import hybrid
    from app.search.semantic import EMBEDDING_MODEL, embed_text
    from app.services import store_service
    from app.services.current_user import get_or_create_default_user

    store_service.settings.ingest_write_path = "bulk"
    client = TestClient(app)
    out = []
    loaded = 0
    with SessionLocal() as s:
        owner = get_or_create_default_user(s)
        owner_id = owner.id
        store = Store(user_id=owner_id, name="bench", url="https://shop.example", domain=f"{uuid.uuid4()}.example",
                      connector_type=ConnectorType.SHOPIFY_JSON, status=StoreStatus.PENDING)
        s.add(store)
        s.commit()
        store_id = store.id

    for n in sizes:
        products = generate(n)
        store_service.settings.max_products_per_store = n + 1
        store_service.settings.refresh_shrink_guard_ratio = 1.0

        class Fake:
            def fetch_products(self, *, limit, _p=products):
                return FetchResult(products=_p, complete=True)
        store_service.build_connector = lambda *a, **k: Fake()
        with SessionLocal() as s:
            t0 = time.perf_counter()
            run_ = store_service.refresh_store(s, store_id=store_id, user_id=owner_id)
            assert run_.result.value == "success", run_.error_message
            ingest_seconds = time.perf_counter() - t0
        loaded = n
        with SessionLocal() as s:
            s.execute(text("ANALYZE products"))
            s.commit()

        latencies: list[float] = []
        result_counts = []
        with SessionLocal() as s:
            for round_ in range(rounds + 1):
                for q in QUERIES:
                    t0 = time.perf_counter()
                    res = hybrid.search_products(s, user_id=owner_id, query=q, limit=40)
                    elapsed = (time.perf_counter() - t0) * 1000
                    s.rollback()
                    if round_ > 0:  # round 0 is warm-up
                        latencies.append(elapsed)
                        result_counts.append(len(res))

        def page_latency(params, cursor_pages: int):
            cursor = None
            for _ in range(cursor_pages):
                body = client.get("/products", params={**params, **({"cursor": cursor} if cursor else {})}).json()
                cursor = body["next_cursor"]
            samples = []
            for _ in range(10):
                t0 = time.perf_counter()
                resp = client.get("/products", params={**params, **({"cursor": cursor} if cursor else {})})
                samples.append((time.perf_counter() - t0) * 1000)
                assert resp.status_code == 200
            return {"p50_ms": round(percentile(samples, 50), 2), "p95_ms": round(percentile(samples, 95), 2)}

        where, params = hybrid._filters(user_id=owner_id, store_ids=None, min_price=None, max_price=None, availability=None)
        q = "merino sweater"
        vec = "[" + ",".join(f"{x:.6f}" for x in embed_text(q)) + "]"
        params.update(query=q, ilike=f"%{q}%", pool=120, vec=vec, model=EMBEDDING_MODEL)
        with SessionLocal() as s:
            plans = {
                "lexical_arm": explain(s, hybrid.lexical_statement(where), params),
                "semantic_arm": explain(s, hybrid.semantic_statement(where), params),
                **catalogue_plans(s, owner_id),
                "substring_fallback": explain(s, text(
                    "SELECT p.id FROM products p WHERE p.name ILIKE :ilike LIMIT 120"), {"ilike": "%sweat%"}),
            }

        row = {
            "n": loaded,
            "bulk_ingest_seconds": round(ingest_seconds, 2),
            "hybrid_search": {
                "queries": len(QUERIES), "rounds": rounds, "samples": len(latencies),
                "p50_ms": round(percentile(latencies, 50), 2),
                "p95_ms": round(percentile(latencies, 95), 2),
                "p99_ms": round(percentile(latencies, 99), 2),
                "mean_ms": round(sum(latencies) / len(latencies), 2),
                "mean_results": round(sum(result_counts) / len(result_counts), 1),
            },
            "catalogue_http_in_process": {
                "first_page_200_rows": page_latency({"sort": "name", "limit": 200}, 0),
                "page_50_200_rows": page_latency({"sort": "name", "limit": 200}, min(50, n // 200 - 1)),
            },
            "plans": plans,
        }
        print({k: v for k, v in row.items() if k != "plans"}, flush=True)
        for name, plan in plans.items():
            print(f"  {name}: indexes={plan['indexes_used']} seq_scans={plan['seq_scans']} exec={plan['execution_ms']} ms", flush=True)
        out.append(row)
        # next size: grow the same store to n_next (generate() is prefix-stable for the same seed)

    return {"benchmark": "search", "environment": environment(), "config": {"sizes": sizes, "rounds": rounds, "limit": 40}, "results": out}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", type=int, nargs="+", default=[10000, 100000])
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    print(save("search", run(args.sizes, args.rounds)))
