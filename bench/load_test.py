"""
Concurrent search load test over real HTTP.

Starts uvicorn (1 process) against the isolated test database that
search_bench.py populated (run that first; this script does NOT reset the
schema), then drives GET /search with N concurrent client threads for a
fixed duration per level.

    TEST_DATABASE_URL=... python bench/load_test.py --concurrency 1 8 32 --seconds 20
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import time

from common import BACKEND, environment, percentile, prepare_database, save

PORT = 8790


def drive(concurrency: int, seconds: float, queries: list[str]) -> dict:
    import httpx

    latencies: list[float] = []
    errors = 0
    lock = threading.Lock()
    deadline = time.perf_counter() + seconds

    def worker(offset: int):
        nonlocal errors
        with httpx.Client(base_url=f"http://127.0.0.1:{PORT}", timeout=30) as client:
            i = offset
            while time.perf_counter() < deadline:
                q = queries[i % len(queries)]
                i += 1
                t0 = time.perf_counter()
                try:
                    ok = client.get("/search", params={"q": q, "limit": 40}).status_code == 200
                except httpx.HTTPError:
                    ok = False
                elapsed = (time.perf_counter() - t0) * 1000
                with lock:
                    if ok:
                        latencies.append(elapsed)
                    else:
                        errors += 1

    threads = [threading.Thread(target=worker, args=(k,)) for k in range(concurrency)]
    started = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.perf_counter() - started
    return {
        "concurrency": concurrency, "seconds": round(wall, 1), "requests": len(latencies), "errors": errors,
        "throughput_rps": round(len(latencies) / wall, 1),
        "p50_ms": round(percentile(latencies, 50), 1), "p95_ms": round(percentile(latencies, 95), 1),
        "p99_ms": round(percentile(latencies, 99), 1),
    }


def main(levels: list[int], seconds: float) -> dict:
    url = prepare_database(reset=False)
    from fixtures import QUERIES
    from sqlalchemy import text

    from app.database.session import SessionLocal

    with SessionLocal() as s:
        products = s.execute(text("SELECT count(*) FROM products WHERE is_active")).scalar_one()
    if products == 0:
        raise SystemExit("No products loaded: run search_bench.py first")

    env = dict(os.environ, DATABASE_URL=url, LOG_LEVEL="WARNING", LOG_FORMAT="text")
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"],
                              cwd=BACKEND, env=env)
    try:
        import httpx
        for _ in range(100):
            try:
                if httpx.get(f"http://127.0.0.1:{PORT}/livez", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        drive(2, 3, QUERIES)  # warm-up, discarded
        results = []
        for level in levels:
            row = drive(level, seconds, QUERIES)
            print(row, flush=True)
            results.append(row)
    finally:
        server.terminate()
        server.wait(timeout=10)
    return {"benchmark": "search_load_http", "environment": environment(), "config": {
        "products": products, "levels": levels, "seconds_per_level": seconds, "uvicorn_workers": 1,
        "sqlalchemy_pool": "default QueuePool (5 + 10 overflow)", "endpoint": "GET /search?limit=40",
    }, "results": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--concurrency", type=int, nargs="+", default=[1, 8, 32])
    parser.add_argument("--seconds", type=float, default=20)
    args = parser.parse_args()
    print(save("load", main(args.concurrency, args.seconds)))
