# ShopDeck

A personal shop-curation and cross-store search tool. You choose up to 8
stores for your deck; ShopDeck parses their catalogues, lets you search
across all of them at once, save things, and get emailed when an
out-of-stock item you're watching comes back — then hands you off cleanly
to the original merchant to actually buy it. No cart, no checkout, no
marketplace — that's deliberately out of scope.

See `docs/architecture.md` for a deeper look at the connector and search
design; the original V1 roadmap this was built against covered scope,
milestones, and UX details in more depth than reproduced here.

## Status

What is implemented **and** covered by automated tests. Measured performance
is in [`bench/README.md`](bench/README.md); nothing here is an estimate.

| Area | Status | Notes |
|---|---|---|
| **Crash-safe store refresh** | Tested | Fetch-completeness contract, refresh run ids, an empty-fetch check and shrink guard before any deactivation, single-transaction catalogue writes, DB-level claim with a fencing token. Failure-injection tests run on both write paths. |
| **Durable job queue** | Tested | PostgreSQL queue claimed with `FOR UPDATE SKIP LOCKED`, separate worker process, leases with renewal and reclaim, exponential backoff with jitter, dead-letter state, manual retry, idempotency keys, worker heartbeats. At-least-once delivery with idempotent handlers. Includes a test that hard-kills a worker process mid-job. |
| **Bulk ingestion** | Tested + benchmarked | `INSERT … ON CONFLICT` batches, content-hash skip of unchanged products, set-based variants/tags, transactional outbox for emails. Bulk and ORM paths are proven row-identical. |
| **Outbound fetching** | Tested | SSRF guard (every redirect hop), per-host token-bucket rate limit and concurrency cap, retries for 429/5xx honouring `Retry-After`, bounded concurrent JSON-LD crawl. |
| **Hybrid product search** | Tested + benchmarked | Generated `tsvector` + GIN, `pg_trgm`, pgvector HNSW, RRF fusion, all filters in SQL, no N+1 (asserted), keyset-paginated catalogue API. Index use checked with `EXPLAIN ANALYZE`. |
| **Document ingestion / hybrid search / RAG** | Tested | TXT/MD/PDF connectors, chunking, RBAC enforced in SQL, grounded `/ask` with citation validation, mock-LLM fallback. Embedding model tracked per vector; dimension mismatches rejected up front. |
| **Live operations UI** | Tested (Vitest + Playwright) | TanStack Query, SSE with reconnect/resume and a polling fallback, ingestion dashboard (jobs, retries, refresh history, throughput), virtualized 100k-row catalogue table with server-side sort/filter, accessible dialogs and keyboard navigation. |
| **Observability** | Tested | JSON logs with request and job ids, `/livez` and `/readyz`, Prometheus metrics (HTTP and search latency, job outcomes and duration, queue depth and age, ingestion rate, DB pool). |
| **Retrieval evaluation** | Implemented, small | `app/evaluation/` runs a deterministic harness over **3 documents and 4 queries** with the mock LLM. It is a regression check, not evidence of retrieval quality. |
| **Test suite** | 194 backend · 16 Vitest · 5 Playwright, all passing | Database tests run only against an isolated, disposable PostgreSQL (see Tests). |

## v1.5 visual system

The base UI moved from v1's dark navy dashboard to a warm, soft, paper-craft
identity — off-white canvas, lavender/lilac primary, pale pink secondary,
soft blue accents, deep plum text, large radii, soft colored shadows.
Tokens live in `frontend/src/index.css`.

The mascot system (`frontend/src/components/mascot/`) mixes origami
paper-fold shapes with a toy pinwheel, styled in the app's own palette
rather than the reference photos' literal colors:

- **`Pinwheel.tsx`** — spins during Add Store; settles with a checkmark badge on success.
- **`PaperBoat.tsx`** — a folded-paper boat, shaded from one base color into 4 facets. Carries each real backend stage label (`Connecting → Scanning → Parsing → Normalizing → Indexing → Ready`) as it flows past the pinwheel's base — one boat per stage, sailing in and out as the *actual* polled status changes, not a scripted delay.
- **`PaperButterfly.tsx`** — the save-heart particle burst, instead of generic sparkles/confetti.

Also new: `RedirectFlight.tsx` (the product card folds and arcs toward a
browser icon before the real tab opens) and `Sparkle.tsx` (flags the #1
search result when it's a strong match). Store cards now render each
store's actual favicon and an `og:image` banner when the store has one,
with a per-store accent color — the store's own `theme-color` meta tag if
set, otherwise a deterministic pastel derived from its domain (see
`backend/app/parsers/identity.py`).



### Backend

```bash
cd backend
python3 -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt

# PostgreSQL 16 with pgvector (or use `docker compose up db`), then:
alembic upgrade head                 # verify DATABASE_URL first: it is the database that gets migrated
uvicorn app.main:app --reload --port 8000
python -m app.worker                 # separate terminal: store refreshes and document jobs run here
```

Config lives in `backend/app/config.py` and an optional `backend/.env`
(see `Settings` for every option). Settings that matter for deployment:
- `DATABASE_URL`;
- `APP_ENV` (anything other than `development` requires a strong
  `JWT_SECRET_KEY`);
- `CORS_ORIGINS`;
- `AUTH_REQUIRED`;
- `INGEST_WRITE_PATH`;
- `ALLOW_PRIVATE_NETWORK_FETCH` (keep it `false` outside local dev).

Admins can't self-register. Create one with
`python -m app.security.create_admin you@example.com`.

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Opens on `http://localhost:5173`, talks to the backend at
`http://127.0.0.1:8000` (set via `frontend/.env` → `VITE_API_BASE_URL`).

### Or everything with Docker Compose

```bash
docker compose up --build
# frontend http://localhost:8080 · API http://localhost:8000 · worker metrics http://127.0.0.1:9101/metrics
```

Services:
- `db` (pgvector);
- `migrate` (one-shot `alembic upgrade head`; the other services wait for
  it to succeed);
- `backend`;
- `worker`;
- `frontend` (production build served by nginx).

Every service has a healthcheck. Host ports can be changed with
`BACKEND_PORT`, `FRONTEND_PORT`, `DB_PORT` and `WORKER_METRICS_PORT`. For a
production-style run:

```bash
APP_ENV=production JWT_SECRET_KEY=$(python -c "import secrets;print(secrets.token_urlsafe(48))") docker compose up --build
```

### First run

A fresh install starts with an **empty deck**: no stores, products or
jobs. Click **Add Store** and paste a store URL. Supported sources:
- a Shopify storefront (`/products.json`);
- a site with schema.org Product JSON-LD;
- a GitHub user, organization or repository URL.

A URL that isn't a recognisable store is rejected in the dialog with the
reason; it isn't saved and doesn't use one of the 8 deck slots. Product
fetching happens in the **worker**, so it must be running (`docker compose`
starts it).

### Upgrading a pre-v2 database

Migration `8fc555def9db` is published history and is kept exactly as
released. It adds `users.role` as `NOT NULL` without a default, so on a
database created **before** it that already has user rows,
`alembic upgrade head` stops at that step. The forward migration
`b5d1c3a8e2f0` adds the default for everyone after it. To get a pre-v2
database past the step, run it once by hand:

```bash
alembic upgrade 957793f46b13:8fc555def9db --sql > step.sql
# edit step.sql: "ADD COLUMN role VARCHAR(50) NOT NULL;"  ->  "ADD COLUMN role VARCHAR(50) NOT NULL DEFAULT 'user';"
psql "$DATABASE_URL" -f step.sql     # postgresql:// form of the URL
alembic upgrade head
```

`tests/test_migrations.py` exercises exactly this path. Databases already
at `8fc555def9db` or later, and fresh installs, need nothing special.

### Tests

Database tests run only against a disposable, isolated PostgreSQL. They
never use `DATABASE_URL` or `backend/.env` (see `backend/tests/conftest.py`).

```bash
# 1. Start the throwaway test database (tmpfs, 127.0.0.1:55432, its own compose project)
docker compose -f docker-compose.test.yml up -d --wait

# 2. Point the tests at it explicitly
export TEST_DATABASE_URL=postgresql+psycopg2://shopdeck_test:shopdeck_test@127.0.0.1:55432/shopdeck_test
#   PowerShell: $env:TEST_DATABASE_URL = "postgresql+psycopg2://shopdeck_test:shopdeck_test@127.0.0.1:55432/shopdeck_test"

# 3. Backend: unit, integration, migration, failure-injection and worker-crash tests
cd backend && source venv/bin/activate
pytest                    # everything; the schema is rebuilt from migrations each run
pytest -m "not db"        # unit tests only, no database needed

# 4. Frontend
cd ../frontend
npx tsc -p tsconfig.app.json --noEmit && npx oxlint
npm test                  # Vitest + React Testing Library
npx playwright install chromium
npm run test:e2e          # Playwright: real API + worker + mock store, on the test database

# Done: stopping the container discards all test data
docker compose -f docker-compose.test.yml down
```

Safety checks, applied before anything is created, migrated or truncated:
- `TEST_DATABASE_URL` must name a database ending in `_test` on a local
  host.
- It must differ from the dev database URL.
- The database must carry the comment `shopdeck-disposable-test-db`, which
  the compose file's init script sets.

Database tests error out, rather than skip, when `TEST_DATABASE_URL`
isn't set. The e2e launcher and the benchmarks apply the same checks.

On Windows, run `npm test` from a path whose drive letter is uppercase
(`C:\...`). With `c:\...`, Node can load Vitest twice and every suite fails
with "failed to find the current suite".

### Benchmarks

See [`bench/README.md`](bench/README.md) for methodology, hardware and
the recorded results: ingestion throughput (ORM vs bulk at 1k/10k/100k),
search latency and query plans at 10k/100k, concurrent HTTP search load,
memory, and frontend rendering of a 100k-row table.

### Deterministic GenAI Evaluation Benchmark

Run the deterministic evaluation pipeline to measure Retrieval Recall@5, Precision@5, MRR, Grounding Coverage, Latency, and Failure Rate:

```bash
cd backend
python -m app.evaluation.evaluator
```

### Quick API Validation

```bash
# 1. Ask RAG across ingested enterprise documents
curl -X POST http://127.0.0.1:8000/ask \
  -H "Content-Type: application/json" \
  -d '{"question": "What indexing methods does pgvector support?", "top_k": 3}'

# 2. Ingest a document programmatically (sync or async background task)
curl -X POST http://127.0.0.1:8000/documents/ingest-text \
  -H "Content-Type: application/json" \
  -d '{"title": "System Arch", "content": "pgvector accelerates semantic retrieval.", "sync": true}'

# 3. Hybrid search over documents (full-text + pgvector)
curl "http://127.0.0.1:8000/search/documents?query=pgvector"
```

## v2: proving the abstraction generalizes

The underlying idea: ShopDeck isn't inherently a shopping app. It's a
user-controlled deck of sources for a given interest — parse, normalize,
store, index, search, hand off to the original source. Shopping was just
the first implementation.

This pass proves that claim rather than just asserting it, by adding a
second, genuinely different connector: **`GitHubConnector`**
(`backend/app/parsers/github_connector.py`), turning a GitHub user/org (or
a single repo) into a source. A repo isn't a product — no price, no
variants — and the existing `NormalizedProduct` shape (name, description,
url, images, tags, plus a `raw_attributes` JSONB escape hatch) already
had room for that. Stars/forks/language live in `raw_attributes`; the
frontend reads them via `asRepoAttributes()` in `types.ts` and swaps price
for a star count, "View on store" for "View on GitHub", and so on,
wherever a product card renders.

A new `Store.kind` column (`shopping` | `developer`) is set automatically
from whichever connector matched the URL — nobody picks a "deck type" up
front, the source itself decides, same as always.

**Why GitHub specifically:** unlike arbitrary shopping sites, `api.github.com`
is a real, always-reachable public API from this sandbox's restricted
network — so this is the one connector with genuine *live* integration
test coverage (`tests/test_github_live_integration.py`) rather than only
a local mock. It's rate-limited to 60 requests/hour per IP unauthenticated;
the test skips gracefully (not a failure) when that's exhausted, which
happened during this session on the shared sandbox IP — a real
demonstration of the reliability handling working as designed, not just
a hypothetical.

**What this pass deliberately did *not* do:** the fuller structural change
implied by "Shopping Deck / Game Deck / Research Deck" as genuinely
separate decks — that needs `User → many Decks → many Sources` rather
than today's one-deck-per-user model, which is its own migration and
worth doing carefully rather than folding into this pass. Today, a
GitHub source and a Shopify source sit side by side in the same 8-slot
deck; a real multi-deck model is the natural next step if you want to
keep, say, a Shopping Deck and a Developer Deck fully separate.

## Architecture notes

See [`docs/architecture.md`](docs/architecture.md):
- connector and fetch-completeness contract;
- refresh transactions and concurrency;
- the durable job queue and its delivery guarantees;
- bulk ingestion;
- hybrid search;
- frontend live data flow;
- observability and security.

## Known limitations

- **Delivery is at-least-once, not exactly-once.** Handlers are idempotent,
  so a re-run converges on the same state. A back-in-stock email can be
  sent twice if a worker crashes between sending and recording completion.
- **Checkpoint resume is not implemented.** A retried refresh re-fetches
  from page 1.
- **Fetching and writing are not streamed.** One transaction applies a
  complete, validated fetch, so memory is bounded by
  `max_products_per_store` rather than by a fetch→write queue.
- **The rate limiter is per process.** Several workers each get their own
  per-host budget.
- **The semantic layer is weak.** The default embedder is a character
  n-gram hashing vectorizer, which catches typos but not synonyms. Real
  models plug in via `EMBEDDING_PROVIDER`; the vector columns are fixed at
  256 dimensions.
- **The retrieval evaluation is tiny.** It uses 3 documents and 4 queries.
- **Large indexes are built inside migrations.** Building an index takes a
  write lock; on a large production table you would build it with
  `CREATE INDEX CONCURRENTLY` outside a transaction.

## Remaining security issues

- **Auth is off by default.** `AUTH_REQUIRED=false` keeps the single-user
  development mode: unauthenticated requests act as the default user. Set
  `AUTH_REQUIRED=true` for any shared deployment. The frontend has no login
  screen yet.
- **`researcher` is self-assignable** by default
  (`SELF_REGISTRATION_ROLES=user,researcher`), and it grants access to
  researcher-restricted documents. Narrow it to `user` for open
  registration.
- **DNS rebinding.** The SSRF guard resolves DNS separately from the HTTP
  connection, so a rebinding attacker with a very short TTL could race it.
  A full fix needs connect-time IP pinning.
- **SSE tokens in the URL.** EventSource can't send headers, so the stream
  accepts `?access_token=`. Tokens in URLs can end up in proxy logs; use
  HTTPS and short-lived tokens.
- **No rate limiting** on login, registration or search.
- **Containers run as non-root, but secrets come from environment
  variables.** There's no secret manager integration.
