# Architecture

## Store connectors

Every store platform gets its own `StoreConnector` subclass in
`backend/app/parsers/`. The contract (`app/parsers/base.py`) is narrow on
purpose:

```
StoreConnector
    .check()          -> cheap reachability + platform detection
    .fetch_products()  -> FetchResult(products, complete, errors, checkpoint, ...)
```

`FetchResult.complete` is covered in detail under "Refresh reliability" below.

`NormalizedProduct` is the only shape anything downstream — the DB layer,
search, the API, the frontend — ever sees. Search doesn't know or care
whether a product came from Shopify's `/products.json` or a hand-parsed
JSON-LD `<script>` tag.

`app/parsers/factory.py` is the single place that picks a connector for a
given URL, trying each registered connector's `.check()` in order. Adding
a new store platform means: write the connector, add one line to
`CANDIDATES` in `factory.py`. Nothing else changes.

### Why Shopify first

Per the roadmap's "start with one cooperative format" rule: Shopify
stores publicly expose a stable, paginated JSON feed at `/products.json`.
No HTML scraping, no anti-bot cat-and-mouse — just a documented-by-
convention API a huge number of real stores already run. That made it the
right connector to prove the architecture on first, and it's the one with
real integration test coverage (`tests/test_store_integration.py`).

The JSON-LD connector (`jsonld_connector.py`) is the fallback for
everything else: it looks for `schema.org/Product` markup, which is a
*standard*, not a platform, so it works across a long tail of stores at
the cost of being less reliable than a platform-specific API. It has unit
test coverage but hasn't been run against a real live store yet — that's
flagged as a next step in the top-level README.

## Refresh reliability

`store_service.refresh_store()` enforces the "one broken store must never
crash the app" rule, and since P0.1 also "one bad refresh must never
corrupt a store's catalogue". Earlier versions could: an empty or
truncated fetch deactivated every product it didn't return, and a
database error during the write left the store stuck in `indexing`.

### Fetch completeness contract

`fetch_products()` returns a `FetchResult` (`app/parsers/base.py`):

| Field | Meaning |
|---|---|
| `products` | what was fetched, even when incomplete (kept for diagnostics and safe upserts) |
| `complete` | `True` only if the connector observed the end of the catalogue |
| `errors` | `FetchIssue(kind, detail, url)` for each reason it stopped early: `http_error`, `bad_status`, `rate_limited`, `malformed_page`, `page_failed`, `limit_reached` |
| `checkpoint` | where a resumed fetch would continue (e.g. `{"next_page": 3}`); diagnostic only for now |

A `FetchResult` with errors cannot be complete; the constructor enforces
this. Per connector:

- **Shopify / GitHub:** complete only after an empty page, or a short
  page consumed in full. A failure on page 2 or later returns what was
  fetched with `complete=False`; that includes non-200 responses, GitHub
  rate limits, transport errors and unexpected payloads. A Shopify 404 on
  a later page is a failure, not "end of feed"; Shopify answers past the
  end with `200 []`. Failure on page 1 means nothing was fetched, so the
  connector raises `StoreUnavailable` as before.
- **JSON-LD:** a product page failing with a transport error, 429, 5xx or
  other non-200 makes the crawl incomplete. 404/410 means the page no
  longer exists, so it is counted as a delisting, not a failure. Hitting
  the crawl budget or `max_products_per_store` with pages unvisited is
  incomplete. Limitation: "complete" is relative to the links found on
  the start page.
- Reaching `max_products_per_store` before the end is always incomplete:
  products past the cap are unknown, not gone. As a result, a store
  larger than the cap never has delistings applied.
- An empty `products` list with `complete=True` means "the store listed
  nothing". With `complete=False` it means "we couldn't tell".

### Refresh run identity

Every refresh is a `StoreRefresh` row whose `id` is the **run id**.
Products the run writes get `products.last_seen_run_id = run id`. The run
row records `result`, `fetch_complete`, `products_found/updated/deactivated`,
and a `diagnostics` JSON (fetch issues, duplicate source ids dropped, the
deactivation decision).

### Deactivation safeguards

Deactivation is the only destructive step, so it requires positive
evidence. It is applied only when **all** of these hold:

1. the fetch is `complete`;
2. it returned at least one product, or the store had no active products
   (an empty fetch never deactivates an existing catalogue);
3. the **shrink guard** doesn't trip. Products that would be deactivated,
   as a share of currently active ones, must be at most
   `refresh_shrink_guard_ratio` (default 0.5). Catalogues with fewer than
   `refresh_shrink_guard_min_products` (default 10) are exempt.

When any of these fails, the fetched products are still upserted (that
data is fresh and removes nothing), nothing is deactivated, the run is
`PARTIAL`, and the store is `DEGRADED` with the reason in `status_detail`.
`SUCCESS`/`READY` means a complete, validated refresh committed. The 0.5
threshold is a conservative judgement, not a measured value: normal churn
between refreshes a few hours apart is small, while losing half the
catalogue at once is more often a broken fetch (redesign, bot-block page,
pagination change). Set it to 1.0 to disable the guard.

Deactivation targets `last_seen_run_id IS DISTINCT FROM <run>`, which
also covers legacy rows with a NULL run id, instead of a
`NOT IN (<every id fetched>)` list.

### Transaction boundaries

1. **Claim** (short transaction on the caller's session): lock the store
   row, insert the run row, set `stores.current_refresh_id = run id`,
   status `connecting`. Commit.
2. **Progress** (short commits): `scanning → parsing → normalizing →
   indexing`. Each update is conditional on still holding the claim.
3. **Fetch** (no transaction open; may take minutes).
4. **Catalogue transaction** (its own session): lock the store row,
   re-check the claim, upsert products, decide and apply deactivation, and
   set `product_count`, the final store status, the run result and the
   released claim. All of this is in **one commit**, so `READY`/`SUCCESS`
   can never be visible without the catalogue it describes.
5. **On any failure** the catalogue session is rolled back explicitly, so
   no product from the failed run survives. The caller's session is rolled
   back before writing the terminal `FAILED` state, so an aborted
   transaction can't block it. The store becomes `DEGRADED` if it still
   has an active catalogue, otherwise `FAILED`.

Back-in-stock alerts are marked triggered inside the catalogue
transaction, and emails go out only after it commits. Delivery is
at-most-once: a failed send is logged, not retried.

### Concurrency protection

The mechanism is a database claim with a fencing token, not an in-memory
lock:

- The claim is taken under `SELECT … FOR NO KEY UPDATE` on the store row,
  so concurrent claimers serialize. The loser records its run as
  `SKIPPED` ("another refresh … already in progress") and does nothing
  else.
- Each later write checks `current_refresh_id = run id`. The catalogue
  transaction does that check while holding the store row lock, which
  also serializes catalogue writers for the store.
- A claim older than `refresh_claim_timeout_minutes` (default 60, above
  the JSON-LD crawl's ~50 min worst case) is presumed abandoned. The next
  refresh closes the old run as `FAILED` and takes over. If the old run
  later wakes up, its fenced writes match nothing and it exits without
  writing.
- A row lock was chosen over `pg_advisory_xact_lock` because the catalogue
  transaction must lock and update that row anyway, and the fencing check
  then happens atomically in the same statement. A session-level advisory
  lock held across the fetch would also pin a pooled connection for the
  whole crawl.
- Tags are global, so they are created with sorted
  `INSERT … ON CONFLICT DO NOTHING`. Concurrent refreshes of *different*
  stores that share a new tag no longer fail with a unique violation, and
  the fixed lock order avoids deadlocks.

### Recovery guarantees and limitations

What the implementation and tests establish (`tests/test_refresh_reliability.py`):

- A run that fails (connector error, database error, Python exception)
  commits **none** of its product writes and ends terminal (`FAILED`) with
  the store out of the running statuses.
- Incomplete, empty or suspiciously shrunken fetches never deactivate
  products, and are never reported as `SUCCESS`.
- Two concurrent refreshes of the same store: one runs, one is `SKIPPED`.
- A stalled run that is taken over cannot overwrite the newer catalogue.
- Retrying after a failure works, and stores left stuck in `indexing` by
  the old code can be refreshed again.

What it does **not** guarantee:

- **No exactly-once execution.** Refreshes run as durable jobs with
  at-least-once delivery (see "Durable job queue"). A refresh can run
  twice: for example, if a worker dies after the catalogue commit but
  before marking its job completed. That is safe, because a second run
  converges on the same catalogue.
- If the database is unreachable when a failure is recorded, the terminal
  state can't be written. It is logged, and the job lease plus the claim
  timeout are the recovery path.
- There is no resume from `checkpoint` yet; a retry re-fetches everything
  (see "Ingestion throughput").
- Over-long strings are clipped to their column length, and over-long
  source ids are shortened with a stable digest suffix. That keeps refresh
  safe but loses the clipped text.

Individual malformed products are still skipped per product inside each
connector's `_safe_normalize()`, and now counted in
`FetchResult.skipped_malformed`. A skipped product is absent from the
fetch, so a complete run can deactivate it; the shrink guard bounds how
many.

## Durable job queue

`app/jobs/` replaces in-process `BackgroundTasks` with a PostgreSQL-backed
queue drained by separate worker processes (`python -m app.worker`).
Store refreshes, async document ingestion and back-in-stock emails all
run as jobs.

**States.** `pending → processing → completed | failed | dead`.
- A retryable error sends the job back to `pending` with `run_after` set
  in the future.
- `failed` means a permanent error, such as an unsupported file type.
- `dead` is the dead-letter state: retries are exhausted, or the lease was
  lost on the final attempt.
- `POST /jobs/{id}/retry` re-queues a `failed` or `dead` job with a fresh
  attempt budget.

**Claiming.** A single statement does the claim:
`UPDATE … WHERE id = (SELECT id … FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING …`.
Competing workers never block on, or double-claim, a row. Jobs that are
due (`run_after <= now`) and jobs whose lease has expired are both
claimable. Each claim increments `attempts`.

**Leases.**
- The claim sets `locked_by` and `lease_expires_at`
  (`job_lease_seconds`, default 60).
- A keepalive thread in the worker renews the lease and writes a heartbeat
  row (`worker_heartbeats`).
- A worker that dies stops renewing; once its lease expires another worker
  reclaims the job.
- A job whose lease expires on its final attempt is dead-lettered by the
  reaper.
- Every state change a worker makes (progress, complete, fail, reschedule)
  is fenced on `(locked_by, attempts)`. A worker that lost its lease
  cannot overwrite the outcome of the attempt that replaced it.

**Backoff.** Exponential with "equal jitter": half the delay
`min(cap, base·2^(n-1))` is fixed and half is random. This spreads out
retries of jobs that failed together, such as many refreshes hitting one
store outage, while keeping a minimum gap.

**Idempotency.**
- **Submission.** A partial unique index on `idempotency_key WHERE status
  IN ('pending','processing')` means a duplicate submission returns the
  existing active job. Refreshes use `store_refresh:{store_id}`. Document
  uploads use a client `Idempotency-Key` or a content hash. Once the job
  finishes, the key is free again.
- **Execution.** Delivery is at-least-once, so every handler is safe to
  repeat:
  - *Document ingestion.* The document, its chunks and the fenced
    `completed` transition commit in **one transaction**. A document never
    exists in a half-processed state; a failure leaves no orphan; and a
    worker that lost its lease rolls back its own document. At most one
    attempt can ever commit a document for a given job.
  - *Store refresh.* P0.1 makes a run idempotent. A re-delivered job takes
    over the store claim left behind by its own dead attempt (via
    `store_refreshes.job_id`) instead of waiting out the claim timeout. A
    `FAILED` refresh is retried with backoff. `PARTIAL` and `SKIPPED` are
    final outcomes, not errors.
  - *Back-in-stock email* (transactional outbox). The `alert_email` job is
    enqueued inside the catalogue transaction, so it exists only if the
    restock committed. A crash after sending but before completion can
    re-send.

**What is tested** (`tests/test_job_queue.py`):
- a worker process hard-killed mid-refresh is recovered by another worker
  after its lease expires;
- a stale ("zombie") worker cannot commit after its job was reclaimed;
- retries exhaust into `dead`, and a manual retry recovers the job;
- 24 jobs across 4 competing workers run exactly once each;
- duplicate submissions return the active job;
- pending jobs survive a worker restart;
- no document is ever visible before its job commits, and none is left
  behind by a failure;
- leases are renewed for long jobs.

**Why PostgreSQL, not Redis, Celery or Kafka.** Postgres is already the
system of record. A same-database queue lets job completion share a
transaction with the work itself, which is what makes document ingestion
and the email outbox atomic. Moving the queue elsewhere would need
distributed coordination this project's scale doesn't justify.

## Ingestion throughput

The catalogue transaction has two write paths, selected with
`INGEST_WRITE_PATH`:

- **`bulk` (default).** One query loads the store's existing
  `(source_id, id, content_hash, availability)`. Products whose
  `content_hash` is unchanged only get their run marker touched, in one
  `UPDATE … WHERE id = ANY(…)`: no re-embedding, and no variant or tag
  rewrite. The hash covers normalized fields, variants, tags and the
  embedding model. New or changed products go through batches of
  `ingest_batch_size` (default 500), each of which:
  - batch-embeds the products;
  - runs `INSERT … ON CONFLICT (store_id, source_id) DO UPDATE … RETURNING id`;
  - replaces their variants and tag links with one `DELETE` plus
    multi-row `INSERT`s.
- **Storage.** `products` uses `fillfactor = 70` so that touching unchanged
  rows (run marker, last seen) can be a HOT update that skips index
  maintenance. At 100k rows that cut re-ingest time by 32–43%. It is still
  not linear, because HOT stops once page free space runs out; see
  `bench/README.md`.
- **`orm`.** The original row-by-row path. It is kept as the benchmark
  baseline and as a parity oracle: `tests/test_ingest_write_paths.py`
  proves both paths write identical rows, and every P0.1 failure-injection
  test runs against both.

**Fetching** (`app/parsers/http.py`), shared by all connectors:
- **SSRF guard.** Every request and every redirect hop is resolved and
  refused if it lands on a loopback, private, link-local, reserved or
  multicast address.
- **Per-host limits.** A token-bucket rate limit and a per-host
  concurrency cap.
- **Retries.** 429 and 502/503/504 responses and transport errors are
  retried with jittered backoff, honouring `Retry-After`. A `Retry-After`
  longer than `http_retry_max_sleep_seconds` is reported as rate-limited
  rather than slept through.
- **JSON-LD crawl.** Product pages are fetched by a bounded thread pool
  (`jsonld_crawl_concurrency`). Submissions stop once `limit` products are
  collected, and results merge in link order, so they stay deterministic.

**Deliberately not done:**
- **Streaming fetch→write.** P0.1's guarantee is that one transaction
  applies the whole catalogue only after a complete, validated fetch.
  Streaming writes while still fetching would hold that transaction open
  across network I/O for the entire crawl. Instead, memory is bounded by
  `max_products_per_store`, and the write is batched.
- **Checkpoint resume.** Connectors report a `checkpoint`, but a retry
  still starts from page 1. Resuming safely needs deactivation to span
  several runs (products seen by run 1 *or* its resumption); that is
  designed but not built.

## Search

**Products** (`app/search/hybrid.py`). Two candidate arms run in SQL, and
both apply owner, active, store, price and availability filters *before*
their LIMIT:

- **Lexical arm.** A generated `search_tsv` column with a GIN index, plus
  an `ILIKE` substring fallback on `name` served by a `pg_trgm` GIN index.
  Ranked by `ts_rank_cd`.
- **Semantic arm.** `embedding vector(256)` with an HNSW cosine index,
  restricted to vectors from the current `EMBEDDING_MODEL`.
  `hnsw.iterative_scan = relaxed_order` lets filtered searches keep
  scanning until enough rows survive the filters.

The arms are fused with **Reciprocal Rank Fusion**:
`w_kw/(k+rank_lex) + w_sem/(k+rank_sem)`. A product found *only*
semantically must clear `product_semantic_min_similarity`; otherwise a
nonsense query would return arbitrary nearest neighbours. Result loading
uses `selectinload` for tags and variants, and a test asserts the
statement count is the same for 5 or 50 results.

**Documents** (`app/search/document_search.py`). Same RRF design, using
generated `tsvector` columns, a trigram index and HNSW. RBAC filtering
happens in SQL in both arms. Chunks record their `embedding_model`, and
vectors from another model are never compared.

**Catalogue table** (`GET /products`). Server-side filters and sort
(name, price with NULLs last, updated). Pagination is **keyset**, so
page N costs the same as page 1. `total` is opt-in. How the query is
written so Postgres can walk an index and stop early:
- partial indexes `(col, id) WHERE is_active`, plus
  `(price DESC NULLS LAST, id DESC)` for price-descending;
- row-comparison boundaries, `(col, id) > (v, id)`;
- a separate NULL-tail phase for the nullable `price` column;
- a plain boolean `is_active` predicate. SQLAlchemy's `is_(True)` renders
  `IS true`, which the planner can't match to a partial index.

At 100k rows this took the first page from 136 ms (sequential scan plus
sort) to 0.7 ms (see `bench/README.md`).

**Embedding configuration.** The vector columns are `vector(256)`. A
provider whose dimension differs is rejected at startup with an
explanation, instead of failing on insert. The OpenAI provider now
requests `dimensions=256` for `text-embedding-3` models.

Index usage is verified with `EXPLAIN ANALYZE` in `bench/search_bench.py`
(results in `bench/README.md`), not assumed.

## Frontend data flow

- **Server state.** TanStack Query handles caching, deduplication, bounded
  retries (none for 4xx) and stale-while-refetching.
- **Live updates.** `GET /events/stream` is a Server-Sent Events stream:
  - Events are `job`, `store` and `queue`.
  - The server polls indexed `updated_at` columns once per second with a
    short-lived session, so an open stream never pins a database
    connection.
  - Event ids are database timestamps, so a reconnect resumes from
    `lastEventId`.
  - `useEventStream` writes events straight into the query cache. It
    reconnects with backoff, and after repeated failures reports `polling`,
    which switches queries to `refetchInterval` fallback.
- **Views** (hash routes):
  - **Deck**: the original UI.
  - **Catalogue**: a virtualized table (TanStack Virtual) with server-side
    sort, filter and keyset infinite loading, ARIA grid semantics and
    roving-tabindex keyboard navigation.
  - **Operations**: queue summary, a jobs table with status, attempts,
    duration, throughput, errors and retry, and per-store refresh history.
- **Accessibility.** Every modal and drawer has `role="dialog"`,
  `aria-modal` and a label. Focus moves into it, Tab is trapped, Escape
  closes it, and focus returns to the opener. Clickable cards are
  keyboard-operable, and icon-only buttons have labels.

## Observability

- **Logs.** Structured JSON logs (`LOG_FORMAT=json`, the default) carry
  `request_id` on API requests (from `X-Request-ID`, echoed back) and
  `job_id`, `job_type` and `attempt` in the worker.
- **Health.** `/livez` means the process is up. `/readyz` means the
  database is reachable **and** the schema is at the Alembic head; it
  reports live workers without failing on them.
- **Prometheus metrics.** `GET /metrics` on the API, and
  `WORKER_METRICS_PORT` (default 9101) on the worker:
  - HTTP latency by route template;
  - search latency;
  - job outcomes and duration;
  - ingested products (changed vs unchanged) and the last refresh rate;
  - collected at scrape time: queue depth by state, age of the oldest due
    job, expired leases, live workers, and DB pool connections.

## Security

- **Registration.** `/auth/register` always creates role `user`; a request
  asking for any other role gets a 403 and nothing is created. Admins come
  from `python -m app.security.create_admin`, and researchers from
  `python -m app.security.set_role`.
- **JWT secret.** Outside `APP_ENV=development` the API refuses to start
  with the default or a short `JWT_SECRET_KEY`.
- **Authentication.** Every user-data route resolves the user through
  one JWT-aware dependency (`get_current_user_optional`); the SSE streams
  check `?access_token=` themselves. Without a token the request is
  refused with 401 whenever `auth_enforced()` is true, which means any
  `APP_ENV` other than `development`, or `AUTH_REQUIRED=true`. Only a
  development install with `AUTH_REQUIRED=false` falls back to the shared
  local default user. `tests/test_auth_enforcement.py` walks every route:
  each one is either protected (and checked to return 401) or on an
  explicit public list.
- **Frontend.** `src/auth/`: the token lives in `localStorage` and is sent
  as `Authorization: Bearer` on every request (and as `access_token` on
  EventSource URLs). A 401 clears it. `GET /auth/config` tells the UI
  whether to show the sign-in screen before anything else. Signing in or
  out clears all cached data and remounts the app.
- **Outbound fetches.** The SSRF guard is described under "Ingestion
  throughput".
- **CORS.** An explicit origin list (`CORS_ORIGINS`); never `*`.
- **Rejected URLs.** A URL that isn't a recognisable store, including one
  the SSRF guard refuses, gets a 422 with the reason. It is never saved as
  a "failed" store occupying a deck slot.
- **Default user.** The single-user default account is created with an
  atomic `INSERT … ON CONFLICT DO NOTHING`. Concurrent first requests used
  to race and fail with a unique violation; the Playwright suite found it.

Remaining gaps are listed in the README.

## Data model

See `backend/app/models/`:
- `Store` / `StoreRefresh`: the refresh-run audit trail;
- `Product` / `ProductVariant` / `Tag`;
- `SavedProduct`, `Alert`;
- `Document` / `DocumentChunk`;
- `Job` / `WorkerHeartbeat`;
- `AuditLog`.

Schema changes are Alembic migrations. Migration history is append-only,
and `8fc555def9db` is left exactly as published.
