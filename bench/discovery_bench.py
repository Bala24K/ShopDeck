"""
Discovery pipeline benchmark: real HTTP against local mock Shopify
storefronts (configurable latency / failures), the real Shopify connector,
extraction, persistence, matching, caching and ranking, on the ISOLATED
test database.

    TEST_DATABASE_URL=... python discovery_bench.py [--queries 30] [--out results/discovery.json]

What it measures (all real timings on this machine; the mock stores only
remove the internet and the retailers' own variability):

  A. cold searches over 4 retailers (fast / medium / slow / failing): per
     retailer latency, time to first result, total completion, results per
     query, connector failure rate
  B. ingestion throughput: synthetic listings through extraction + upsert +
     matching, in search-page-sized batches
  C. a Zipf-distributed repeated-query workload: cache hit ratio, cached vs
     live latency, duplicate rate (listings returned vs new rows written)
  D. concurrent searches (1, 4, 8 at once)
  E. memory: tracemalloc peak of one search + process RSS growth

Limitations: mock latency is injected with sleep(); real retailers add
TLS, bigger payloads, rate limits and variance. This is one machine.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import statistics
import sys
import threading
import time
import tracemalloc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("ALLOW_PRIVATE_NETWORK_FETCH", "true")
os.environ.setdefault("HTTP_RATE_LIMIT_PER_HOST", "0")      # mock stores: don't measure our own politeness throttle
os.environ.setdefault("HTTP_RETRY_BASE_SECONDS", "0.05")

from common import PeakRSS, RESULTS, environment, percentile, prepare_database  # noqa: E402

BRANDS = ["ASUS", "Acer", "HP", "Lenovo", "Dell", "MSI"]
GPUS = ["RTX 3050", "RTX 4050", "RTX 4060", "RTX 4070"]
CPUS = ["Core i5", "Core i7", "Ryzen 5", "Ryzen 7"]
FITS = ["Oversized", "Relaxed", "Regular"]
COLOURS = ["Black", "White", "Navy", "Olive"]


def catalogue(seed: int, n: int = 400) -> list[dict]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        if i % 2 == 0:
            title = (f"{rng.choice(BRANDS)} {rng.choice(['TUF', 'Nitro', 'Victus', 'LOQ', 'G15', 'Katana'])} {rng.choice(CPUS)} "
                     f"{rng.choice([8, 16, 32])}GB DDR5 {rng.choice([512, 1024])}GB SSD {rng.choice(GPUS)} 15.6\" 144Hz laptop")
            price = rng.randrange(45000, 140000, 10)
            options, variants = ["Title"], [{"id": seed * 100000 + i * 10, "title": "Default", "price": price * 100, "available": rng.random() > 0.2}]
        else:
            title = f"{rng.choice(FITS)} {rng.choice(['Cotton', 'Linen Blend', 'Pique'])} T-Shirt {rng.choice(COLOURS)}"
            price = rng.randrange(399, 2499, 10)
            options = [{"name": "Size", "values": ["S", "M", "L"]}]
            variants = [{"id": seed * 100000 + i * 10 + k, "title": s, "options": [s], "price": price * 100, "available": rng.random() > 0.3}
                        for k, s in enumerate(["S", "M", "L"])]
        out.append({"id": seed * 100000 + i, "handle": f"p{seed}-{i}", "title": title, "price": price, "options": options,
                    "variants": variants, "body": "<p>100% cotton, 220 GSM.</p>" if i % 2 else ""})
    return out


def make_store(seed: int, latency: float, fail: bool):
    products = catalogue(seed)
    by_handle = {p["handle"]: p for p in products}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            time.sleep(latency)
            if fail:
                return self._send(503, {"error": "down"})
            url = urlparse(self.path)
            if url.path == "/search/suggest.json":
                q = set(re.findall(r"[a-z0-9]+", parse_qs(url.query).get("q", [""])[0].lower()))
                scored = sorted(products, key=lambda p: -len(q & set(re.findall(r"[a-z0-9]+", p["title"].lower()))))
                hits = [p for p in scored if q & set(re.findall(r"[a-z0-9]+", p["title"].lower()))][:10]
                return self._send(200, {"resources": {"results": {"products": [{
                    "id": p["id"], "handle": p["handle"], "title": p["title"], "vendor": p["title"].split()[0], "type": "",
                    "price": f"{p['price']:.2f}", "price_min": f"{p['price']:.2f}", "price_max": f"{p['price']:.2f}",
                    "available": True, "body": p["body"], "url": f"/products/{p['handle']}", "variants": []} for p in hits]}}})
            if url.path.startswith("/products/") and url.path.endswith(".js"):
                p = by_handle.get(url.path[len("/products/"):-3])
                if not p:
                    return self._send(404, {})
                return self._send(200, {"id": p["id"], "title": p["title"], "handle": p["handle"], "vendor": p["title"].split()[0],
                                        "type": "", "description": p["body"], "options": p["options"], "images": [], "variants": p["variants"]})
            return self._send(404, {})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


QUERIES = [
    "RTX 4060 laptop with 16GB RAM under 90000 rupees", "gaming laptop RTX 4070 32GB", "Ryzen 7 laptop 16GB under ₹80,000",
    "Core i5 laptop 512GB SSD under 60000 rupees", "oversized cotton t-shirt under ₹1500", "black relaxed t-shirt",
    "linen blend t-shirt navy", "RTX 4050 laptop under ₹75,000", "durable oversized cotton t-shirt under ₹1,500",
    "reliable laptop with good battery life under ₹70,000", "16GB DDR5 1TB SSD laptop", "pique t-shirt olive",
]


def summarize(values: list[float]) -> dict:
    if not values:
        return {}
    return {"n": len(values), "p50": round(percentile(values, 50), 1), "p95": round(percentile(values, 95), 1),
            "mean": round(statistics.mean(values), 1), "max": round(max(values), 1)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries", type=int, default=24)
    ap.add_argument("--workload", type=int, default=150)
    ap.add_argument("--out", default=str(RESULTS / "discovery.json"))
    args = ap.parse_args()
    prepare_database(reset=True)

    from sqlalchemy import func, select, text

    from app.config import get_settings
    from app.database.session import SessionLocal
    from app.discovery.extraction import extract_listing
    from app.discovery.matching import match_listings
    from app.discovery.persistence import upsert_listings
    from app.discovery.query import interpret
    from app.discovery.search import DiscoverySearch, ensure_categories
    from app.models.discovery import Listing, Retailer
    from app.services.current_user import get_or_create_default_user

    stores = {"fast": make_store(1, 0.03, False), "medium": make_store(2, 0.12, False),
              "slow": make_store(3, 0.35, False), "failing": make_store(4, 0.05, True)}
    with SessionLocal() as s:
        ensure_categories(s)
        for name, srv in stores.items():
            s.add(Retailer(key=f"bench-{name}", name=f"Bench {name}", connector_type="shopify",
                           base_url=f"http://127.0.0.1:{srv.server_address[1]}", region="IN", currency="INR",
                           categories=[], status="live", policy={"search_mode": "predictive"}))
        s.commit()
        user_id = get_or_create_default_user(s).id

    base = get_settings().model_copy(update={"discovery_search_deadline_seconds": 15.0, "discovery_retailer_timeout_seconds": 12.0,
                                             "discovery_detail_fetch_limit": 10, "discovery_review_fetch_limit": 0})
    result: dict = {"environment": environment(), "config": {
        "retailers": {"fast": "30 ms/request", "medium": "120 ms/request", "slow": "350 ms/request", "failing": "HTTP 503"},
        "detail_fetch_limit": 10, "page_size": "10 (Shopify predictive search maximum)", "max_pages": 1,
        "http_rate_limit_per_host": "disabled for mock stores", "http_retries": get_settings().http_max_retries}}

    # ---------------------------------------------------------------- A: cold searches
    cold = DiscoverySearch(settings=base.model_copy(update={"discovery_cache_fresh_seconds": 0, "discovery_cache_stale_seconds": 0}))
    per_retailer: dict[str, list[float]] = {k: [] for k in stores}
    first, total, returned, statuses = [], [], [], {k: {} for k in stores}
    for i in range(args.queries):
        q = QUERIES[i % len(QUERIES)]
        t0 = time.perf_counter()
        run = cold.run(interpret(q), user_id=user_id)
        total.append((time.perf_counter() - t0) * 1000)
        if run.first_result_ms is not None:
            first.append(run.first_result_ms)
        returned.append(len(run.listing_ids))
        for key, o in run.outcomes.items():
            name = key.removeprefix("bench-")
            if o.latency_ms is not None and o.status == "ok":
                per_retailer[name].append(o.latency_ms)
            statuses[name][o.status] = statuses[name].get(o.status, 0) + 1
    with SessionLocal() as s:
        rows_after_a = s.execute(select(func.count()).select_from(Listing)).scalar_one()
    result["A_cold_search"] = {
        "listings_returned_total": sum(returned), "listing_rows_created": rows_after_a,
        "queries": args.queries, "total_ms": summarize(total), "time_to_first_result_ms": summarize(first),
        "per_retailer_latency_ms": {k: summarize(v) for k, v in per_retailer.items()},
        "results_per_query": summarize(returned), "retailer_outcomes": statuses,
        "connector_failure_rate": {k: round(1 - v.get("ok", 0) / max(1, sum(v.values())), 3) for k, v in statuses.items()},
    }
    print("A", json.dumps(result["A_cold_search"]["total_ms"]), json.dumps(result["A_cold_search"]["time_to_first_result_ms"]))

    # ---------------------------------------------------------------- B: ingestion throughput
    from app.discovery.connectors.base import RawListing, RawVariant
    from app.parsers.base import ParsedAvailability
    from decimal import Decimal
    synthetic = []
    for p in catalogue(99, 2000):
        synthetic.append(RawListing(
            source_product_id=str(p["id"]), title=p["title"], url=f"https://bench.invalid/{p['handle']}", description=p["body"],
            price_min=Decimal(p["price"]), price_max=Decimal(p["price"]), currency="INR", availability=ParsedAvailability.IN_STOCK,
            variants=[RawVariant(str(v["id"]), options=dict(zip([o["name"] if isinstance(o, dict) else o for o in p["options"]], v.get("options") or [])),
                                 price=Decimal(v["price"]) / 100, currency="INR") for v in p["variants"]]))
    with SessionLocal() as s:
        bench_retailer = s.execute(select(Retailer.id).where(Retailer.key == "bench-fast")).scalar_one()
    timings = {"extract": 0.0, "upsert": 0.0}
    batches = []
    for i in range(0, len(synthetic), 10):
        batch = synthetic[i:i + 10]
        t0 = time.perf_counter()
        items = [(r, extract_listing(r, None)) for r in batch]
        timings["extract"] += time.perf_counter() - t0
        with SessionLocal() as s:
            t0 = time.perf_counter()
            batches.append(upsert_listings(s, retailer_id=bench_retailer, items=items))
            s.commit()
            timings["upsert"] += time.perf_counter() - t0
    ingest_s = timings["extract"] + timings["upsert"]
    # Matching runs as a background job per stored page; measured separately,
    # one transaction per 10-listing batch, against a table that already holds
    # all 2,000 + the search listings (worst case for candidate lookups).
    t0 = time.perf_counter()
    for ids in batches:
        with SessionLocal() as s:
            match_listings(s, ids)
            s.commit()
    match_s = time.perf_counter() - t0
    result["B_ingestion"] = {"listings": len(synthetic), "batch_size": 10,
                             "ingest_listings_per_s": round(len(synthetic) / ingest_s, 1),
                             "seconds_by_stage": {k: round(v, 2) for k, v in timings.items()},
                             "matching_listings_per_s": round(len(synthetic) / match_s, 1), "matching_s": round(match_s, 2),
                             "note": "ingest = extraction + upsert (search path); matching = background job"}
    print("B", json.dumps(result["B_ingestion"]))

    # ---------------------------------------------------------------- C: repeated-query workload
    with SessionLocal() as s:
        s.execute(text("DELETE FROM query_cache"))
        s.commit()
        before_rows = s.execute(select(func.count()).select_from(Listing)).scalar_one()
    warm = DiscoverySearch(settings=base)
    rng = random.Random(7)
    weights = [1 / (k + 1) for k in range(len(QUERIES))]   # Zipf-like popularity
    pages = hits = 0
    hit_ms, miss_ms = [], []
    listings_returned = 0
    for _ in range(args.workload):
        q = rng.choices(QUERIES, weights)[0]
        t0 = time.perf_counter()
        run = warm.run(interpret(q), user_id=user_id)
        ms = (time.perf_counter() - t0) * 1000
        live_ok = [o for o in run.outcomes.values() if o.status == "ok"]
        cached = [o for o in live_ok if o.cache == "fresh"]
        pages += len(live_ok)
        hits += len(cached)
        (hit_ms if live_ok and len(cached) == len(live_ok) else miss_ms).append(ms)
        listings_returned += sum(len(o.listing_ids) for o in live_ok)
    with SessionLocal() as s:
        after_rows = s.execute(select(func.count()).select_from(Listing)).scalar_one()
    result["C_workload"] = {
        "searches": args.workload, "distinct_queries": len(QUERIES), "distribution": "Zipf-like (weight 1/rank)",
        "retailer_pages": pages, "cache_hits": hits, "cache_hit_ratio": round(hits / max(1, pages), 3),
        "all_cached_search_ms": summarize(hit_ms), "searches_with_live_fetch_ms": summarize(miss_ms),
        "listings_returned": listings_returned, "new_listing_rows": after_rows - before_rows,
        "duplicate_rate": round(1 - (after_rows - before_rows) / max(1, listings_returned), 3),
        "note": "duplicate_rate = share of returned listings that did NOT create a new row (already stored)",
    }
    print("C", json.dumps({k: result["C_workload"][k] for k in ("cache_hit_ratio", "duplicate_rate")}))

    # ---------------------------------------------------------------- D: concurrency
    conc = {}
    for n in (1, 4, 8):
        with SessionLocal() as s:          # cold: no cached pages from earlier phases
            s.execute(text("DELETE FROM query_cache"))
            s.commit()
        lat: list[float] = []
        lock = threading.Lock()
        searcher = DiscoverySearch(settings=base.model_copy(update={"discovery_cache_fresh_seconds": 0, "discovery_cache_stale_seconds": 0}))

        def one(q):
            t0 = time.perf_counter()
            searcher.run(interpret(q), user_id=user_id)
            with lock:
                lat.append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        rounds = 3
        for r in range(rounds):
            threads = [threading.Thread(target=one, args=(QUERIES[(r * n + k) % len(QUERIES)],)) for k in range(n)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        wall = time.perf_counter() - t0
        conc[str(n)] = {"searches": n * rounds, "latency_ms": summarize(lat), "searches_per_s": round(n * rounds / wall, 2)}
        print("D", n, json.dumps(conc[str(n)]))
    result["D_concurrency"] = conc

    # ---------------------------------------------------------------- E: memory
    one_search = DiscoverySearch(settings=base.model_copy(update={"discovery_cache_fresh_seconds": 0, "discovery_cache_stale_seconds": 0}))
    with PeakRSS() as rss:
        tracemalloc.start()
        one_search.run(interpret(QUERIES[0]), user_id=user_id)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    result["E_memory"] = {"tracemalloc_peak_mb_one_search": round(peak / 2**20, 2), "rss_growth_mb_one_search": rss.delta_mb}
    print("E", json.dumps(result["E_memory"]))

    for srv in stores.values():
        srv.shutdown()
    Path(args.out).write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print("wrote", args.out)


if __name__ == "__main__":
    main()
