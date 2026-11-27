# Benchmarks

Reproducible measurements of ShopDeck's ingestion write path, search, and
frontend rendering. Every number below was produced by the scripts in
this directory on the machine described here. Raw output is in
[`results/`](results/). Nothing is estimated.

## Environment

| | |
|---|---|
| Machine | Windows 11, Intel Family 6 Model 186 (10 physical / 16 logical cores), 15.7 GB RAM |
| Python | 3.13.2 (benchmark process = the same code path the worker runs) |
| PostgreSQL | 16.15 + pgvector 0.8.7, in Docker Desktop (`docker-compose.test.yml`, data on tmpfs) |
| PG settings | defaults: `shared_buffers=128MB`, `work_mem=4MB`, `effective_cache_size=4GB` |
| Embeddings | in-process hashing vectorizer, 256 dimensions |
| Repeats | 1 run per configuration, so treat differences under ~10% as noise |

These are single-machine, Docker-on-Windows numbers. Absolute values will
differ elsewhere; use them for the **relative** comparisons each
benchmark was designed to show.

## How to run

```bash
docker compose -f docker-compose.test.yml up -d --wait
export TEST_DATABASE_URL=postgresql+psycopg2://shopdeck_test:shopdeck_test@127.0.0.1:55432/shopdeck_test
pip install -r bench/requirements.txt          # psutil (plus backend/requirements.txt)
cd bench
python ingest_bench.py --sizes 1000 10000 100000 --orm-max 10000   # ~15 min
python search_bench.py --sizes 10000 100000 --rounds 5             # ~6 min
python load_test.py --concurrency 1 8 32 --seconds 20              # after search_bench (reuses its data)
cd ../frontend && npx playwright test -c playwright.bench.config.ts
```

All scripts refuse to run without `TEST_DATABASE_URL`. They apply the
test suite's safety checks (a `_test` database carrying the disposable
marker) and **wipe that database**. The synthetic catalogue
([`fixtures.py`](fixtures.py)) is deterministic: the same seed produces
the same products.

## 1. Ingestion write path: ORM vs bulk

`ingest_bench.py` times `refresh_store()` with a connector that returns a
pre-generated catalogue. That isolates the database write path; network
time is excluded. The timing covers the whole P0.1 catalogue transaction:
claim and progress commits, dedupe, embedding, upserts, variants, tags,
the deactivation decision, and the commit.

Scenarios:
- **initial**: an empty store receives N new products.
- **unchanged**: the same catalogue is ingested again.
- **changed**: about 10% of products changed.

Raw data: `results/ingest_fillfactor100.json`.

| N | Path | Scenario | Seconds | Products/s | SQL statements |
|---:|---|---|---:|---:|---:|
| 1,000 | ORM | initial | 11.09 | 90 | 5,844 |
| 1,000 | bulk | initial | 1.82 | 549 | 30 |
| 1,000 | ORM | unchanged | 10.56 | 95 | 5,669 |
| 1,000 | bulk | unchanged | 0.36 | 2,794 | 21 |
| 10,000 | ORM | initial | 115.87 | 86 | 58,001 |
| 10,000 | bulk | initial | 20.95 | 477 | 120 |
| 10,000 | ORM | unchanged | 123.34 | 81 | 55,983 |
| 10,000 | bulk | unchanged | 4.94 | 2,027 | 22 |
| 10,000 | ORM | changed | 118.60 | 84 | 55,984 |
| 10,000 | bulk | changed | 6.03 | 1,658 | 33 |
| 100,000 | bulk | initial | 261.60 | 382 | 1,020 |
| 100,000 | bulk | unchanged | 96.23 | 1,039 | 40 |
| 100,000 | bulk | changed | 109.71 | 912 | 144 |

**What this shows:**
- **Initial load.** At 10k products the bulk path is **5.5× faster**
  (116 s → 21 s) and runs **483× fewer SQL statements** (58,001 → 120).
- **Re-ingesting unchanged data.** The content-hash skip makes it
  **25× faster** at 10k (123 s → 4.9 s). The ORM path rewrites every row
  every time.
- **ORM at 100k was not run.** At the measured ~85 products/s, each
  scenario would take about 20 minutes. Its cost per product is flat, so
  it would be roughly 1,170 s per scenario; that figure is extrapolated,
  not measured.
- **Peak RSS growth.** The bulk path's process grew by 21 MB at 1k,
  32–38 MB at 10k, and 147–193 MB at 100k (the whole fetched catalogue is
  held in memory by design, bounded by `max_products_per_store`).

### Finding: index maintenance on "unchanged" rows

The bulk path's *unchanged* time grew faster than linearly: 0.36 s at 1k,
4.9 s at 10k, 96 s at 100k.

**Cause.** Products are skipped, but each one is still touched (run id,
last seen). With full heap pages Postgres can't do a HOT update, so every
touched row gets new entries in every index, including the GIN and HNSW
indexes, which are expensive to insert into.

**Fix applied.** `ALTER TABLE products SET (fillfactor = 70)` (migration
`e7a9c1d3f5b6`). The touched columns aren't indexed, so updates that find
free space on the page become HOT and skip index work. After the change,
42.6% of all `products` updates were HOT, measured with
`pg_stat_user_tables`. Raw data:
`results/ingest_bulk_fillfactor70.json`.

| N | Scenario | fillfactor 100 | fillfactor 70 | Change |
|---:|---|---:|---:|---:|
| 1,000 | unchanged | 0.36 s | 0.28 s | −22% |
| 10,000 | unchanged | 4.94 s | 3.55 s | −28% |
| 10,000 | changed | 6.03 s | 3.91 s | −35% |
| 100,000 | unchanged | 96.23 s | 65.60 s | −32% |
| 100,000 | changed | 109.71 s | 62.23 s | −43% |
| 100,000 | initial | 261.60 s | 253.26 s | −3% (noise) |

**It is still not linear.** HOT updates stop once a page's free space is
used up. The structural fix is to not rewrite unchanged rows at all, by
tracking "seen in run" outside the products table. That changes the P0.1
run-identity contract, so it's left as follow-up work.

## 2. Search latency and query plans

`search_bench.py` loads 10k and then 100k products. It runs the hybrid
product search (`limit=40`) over 20 fixed queries for 5 rounds, after a
discarded warm-up round, and records `EXPLAIN (ANALYZE, BUFFERS)` of the
exact SQL the application sends. Latency is service-level: Python plus SQL
in-process, with no HTTP. Raw data: `results/search.json`.

**Hybrid product search** (`search_products`, 40 results, 100 samples per size):

| Products | p50 | p95 | p99 | mean |
|---:|---:|---:|---:|---:|
| 10,000 | 31.8 ms | 41.5 ms | 67.0 ms | 33.9 ms |
| 100,000 | 38.6 ms | 57.1 ms | 70.2 ms | 41.5 ms |

A 10× larger catalogue costs +21% at p50. Most of the time is fixed
per-query work in Python (embedding the query, RRF fusion, loading and
serializing 40 products with their tags and variants), not the SQL.

**Query plans** (`EXPLAIN (ANALYZE, BUFFERS)` of the application's own SQL):

| Query | 10,000 rows | 100,000 rows |
|---|---|---|
| Lexical arm (full text + substring) | GIN `ix_products_search_tsv` + trigram `ix_products_name_trgm`, 3.6 ms | same indexes, 10.5 ms |
| Semantic arm (vector) | **sequential scan**, 7.0 ms (planner's choice at this size) | HNSW `ix_products_embedding_hnsw`, 3.8 ms |
| Substring-only `ILIKE … LIMIT 120` | sequential scan, 1.4 ms | sequential scan, 5.6 ms (stops early once it has 120 matches) |

### Finding: the catalogue query wasn't using its indexes

The first 100k run showed every catalogue query (`GET /products`) doing a
**sequential scan plus sort: 118–136 ms in SQL, 133 ms p50 over HTTP.**
Two separate causes, both fixed (raw data:
`results/search_catalogue_after_fix.json`):

1. **The original indexes didn't fit the query.** They were
   `(store_id, col, id)`, but the catalogue spans all of a user's stores,
   so Postgres can't read rows in sort order from them. They were replaced
   with `(col, id) WHERE is_active`, plus `(price DESC NULLS LAST, id DESC)`
   for price-descending. Keyset boundaries became row comparisons
   (`(col, id) > (v, id)`), which work as index conditions; the earlier
   OR-expansion did not. `NULLS LAST` is now only used for the nullable
   `price` column, so descending sorts on `name` and `last_updated` are
   backward index scans.
2. **The ORM predicate defeated the partial indexes.** SQLAlchemy's
   `is_active.is_(True)` renders `is_active IS true`. The planner can't
   prove that implies `WHERE is_active`, because `IS` treats NULL
   differently, so it never considered the indexes. A plain boolean
   predicate fixed it.

| Catalogue query, 100k rows | Before | After |
|---|---:|---:|
| SQL, name asc, first page | 136.3 ms (seq scan + sort) | **0.67 ms** (`ix_products_active_name_id`) |
| SQL, name asc, page ~250 (keyset) | 121.1 ms | **1.20 ms** |
| SQL, price desc, first page | 118.1 ms | **1.01 ms** (`ix_products_active_price_desc_id`) |
| SQL, updated desc, first page | 121.3 ms | **1.46 ms** (`ix_products_active_updated_id`) |
| HTTP p50, first page of 200 rows | 132.8 ms | **18.6 ms** |
| HTTP p50, page 50 | 127.9 ms | **17.5 ms** |

Page 50 costs the same as page 1, which is what keyset pagination is for.
At 10k rows the planner still prefers a sequential scan (about 8 ms),
which is reasonable at that size.

This finding is why "index utilization" claims in this project are only
made from `EXPLAIN ANALYZE` output: two indexes that looked right on paper
were never used.

## 3. Concurrent search load (HTTP)

`load_test.py` starts one uvicorn process on the 100k-product
database. Client threads call `GET /search?limit=40` for 20 seconds per
concurrency level, after a discarded warm-up. Raw data: `results/load.json`.

| Concurrent clients | Requests | Errors | Throughput | p50 | p95 | p99 |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 421 | 0 | 21.0 req/s | 43.6 ms | 71.3 ms | 89.0 ms |
| 8 | 1,009 | 0 | 50.2 req/s | 150.2 ms | 213.9 ms | 246.5 ms |
| 32 | 917 | 0 | 44.6 req/s | 632.0 ms | 980.2 ms | 1,141.7 ms |

**Throughput saturates at about 50 req/s for one API process.** Going from
8 to 32 clients adds only queueing delay: p50 rises from 150 ms to 632 ms
with no extra throughput. Each search is about 40 ms of mostly Python CPU
(query embedding, fusion, serializing 40 products with tags and variants),
and one process can't parallelize that because of Python's global
interpreter lock. The SQL arms themselves take 4–11 ms. The next steps
would be several uvicorn workers or processes, and trimming the
per-result serialization. Neither has been measured yet. There were no
errors at any level.

## 4. Frontend: catalogue table with large datasets

`frontend/e2e/bench/catalogue-render.bench.ts` (Playwright, headless
Chromium, 1280×900). It runs against the Vite dev build, which is
unminified, with the API mocked in the browser and 200-row keyset pages.
The test scrolls 400 px per animation frame for 240 frames. Raw data:
`results/frontend.json`.

| Dataset | First row visible | DOM rows initially | Max DOM rows while scrolling | Frame p50 / p95 / max | Frames over 50 ms | JS heap |
|---:|---:|---:|---:|---|---:|---:|
| 1,000 | 3,350 ms* | 27 | 39 | 16.7 / 33.3 / 50.0 ms | 0 | 29.8 MB |
| 10,000 | 365 ms | 27 | 39 | 16.7 / 33.3 / 50.0 ms | 0 | 26.3 MB |
| 100,000 | 344 ms | 27 | 39 | 16.7 / 33.3 / 33.4 ms | 0 | 37.8 MB |

\* The first test run includes Vite compiling modules on demand. The 10k
and 100k runs are warm.

**What this shows:**
- **Virtualization works.** The DOM holds the same ~39 rows whether the
  dataset is 1k or 100k.
- **Frame times stay at the 60 Hz frame budget.** The 33 ms p95 is two
  frames under headless rAF quantization.
- **No long frames** occurred at any size.

During the 240-frame scroll on the 10k and 100k datasets, 2,400 rows were
loaded in 12 keyset requests. The scroll position is bounded by the rows
already loaded, so data fetching, not rendering, set the pace. There is no
non-virtualized baseline in this benchmark.

## 5. Shopping research pipeline (query-driven discovery)

`discovery_bench.py` runs the real pipeline over real HTTP against four
local mock Shopify storefronts:
- query interpretation;
- the Shopify connector, including predictive search and product pages;
- extraction;
- persistence;
- background matching;
- caching;
- ranking.

The stores answer in 30 ms ("fast"), 120 ms ("medium") and 350 ms
("slow"), and one always returns 503 ("failing"). Each has 400 synthetic
products. Raw data: `results/discovery.json`.

```bash
python discovery_bench.py            # ~6 min
```

Configuration:
- 1 page per retailer: Shopify predictive search returns at most 10 products.
- Up to 10 product pages per page, 4 fetched in parallel per retailer.
- The HTTP rate limit is disabled for the mock stores, so the benchmark doesn't measure our own politeness throttle.
- The per-host connection cap (4) is kept.
- 2 HTTP retries.

| Measure | Result |
|---|---|
| Cold search over 4 retailers, total (24 queries) | p50 **2.33 s**, p95 2.45 s |
| Time to first result | p50 **0.80 s**, p95 0.96 s |
| Per-retailer latency including both persistence passes (fast / medium / slow) | p50 1.08 s / 1.42 s / 2.32 s |
| Connector failure rate (fast / medium / slow / failing) | 0 / 0 / 0 / 1.0 (24 of 24 reported as `failed`; the other retailers' results unaffected) |
| Results per query | 30 |
| Duplicates (cold run) | 720 listings returned → 266 rows created |
| Repeated workload: 150 searches over 12 queries, Zipf-like | cache hit ratio **0.933**; fully cached search p50 **19 ms**; searches with a live fetch p50 2.27 s; 4,500 listings returned, **0** new rows |
| Ingestion: extraction + upsert, 2,000 listings in 10-listing pages | **89.5 listings/s** (extraction 3.0 s, upsert 19.3 s) |
| Matching (background job), same 2,000 listings, table holding ~2,300 | **24.9 listings/s** |
| Concurrent searches, all on the same 4 stores: 1 / 4 / 8 at once | p50 2.15 / 5.97 / 8.37 s; 0.47 / 0.67 / 0.85 searches/s |
| Memory, one search | tracemalloc peak 1.8 MB; RSS +2.2 MB |

**What the first run found** (fixed, then re-measured):
- **Results waited for everything.** Results were shown only after every
  product page and all matching had finished. Results are now shown as
  soon as the search page is stored, product pages are fetched 4 at a
  time, and matching is a background job. Cold p50 went from 5.85 s to
  2.33 s; time to first result from 2.33 s to 0.80 s.
- **Concurrent searches deadlocked** on `match_decisions` upserts that
  locked pairs in different orders. Upserts now run in a fixed pair order,
  inside a job that retries; a regression test covers it.
- **Matching was slow**: 10 listings/s, mostly identifier lookups and a
  trigram scan. `EXPLAIN ANALYZE` showed the `%` trigram arm doing a
  sequential scan in which 916 of 1,146 near-identical laptop titles
  passed the threshold (about 45 ms), against 3 ms for the HNSW arm.
  Candidates now come from HNSW plus exact GTIN, with identifiers loaded
  in one query: 24.9 listings/s.
- **A registry race:** concurrent first searches raised
  `unknown connector type 'shopify'`. Fixed with a lock.

**Limits of these numbers:**
- **Latency is simulated.** The mock stores inject latency with `sleep()`;
  real retailers add TLS, larger pages, rate limits and variance. The live
  Shopify runs in `docs/discovery.md` saw about 1.4–1.6 s to first result
  from India-hosted stores.
- **The concurrency limit isn't isolated.** The curve flattens because
  every search hits the same 4 hosts and the HTTP layer caps connections
  per host at 4. That reading has not been confirmed by an experiment.
- **One machine, one run.**
