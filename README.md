# ShopDeck

A shop-curation and shopping-research tool with two modes:

- **Deck.** Choose up to 8 stores. ShopDeck parses their catalogues so you
  can search all of them at once, save things, and get an email when an
  out-of-stock item comes back.
- **Research.** Describe a product in plain language, for example
  "comfortable daily running shoes under ₹5,000". ShopDeck works out the
  category and your requirements, asks suitable retailers targeted
  questions without downloading their catalogues, checks and normalises
  what comes back, and ranks it against your requirements. Every result
  comes with evidence, drawbacks and a source link. See
  [`docs/discovery.md`](docs/discovery.md).

Both modes feed the same **grounded Q&A (RAG)**. Every catalogue product
and every research listing is turned into a structured document (overview,
specifications, variants, description, reviews), chunked, embedded and
indexed automatically, so you can ask "which of these is linen and in stock
in L?" about the results you're looking at. Answers quote only what was
collected and cite the product page. See
[Product knowledge](#product-knowledge-deck-and-research-feed-rag).
Answers are written by **Gemini** (free tier) or OpenAI when a key is
configured. Without one, an offline extractive mock answers, which is also
the automatic fallback. See [Using a real LLM](#using-a-real-llm).

Either way, it hands you off to the original merchant to buy. No cart, no
checkout, no marketplace: that's deliberately out of scope.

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
| **Document ingestion / hybrid search / RAG** | Tested | TXT/MD/PDF connectors, chunking, RBAC enforced in SQL, grounded `/ask` with citation validation. Answers come from Gemini or OpenAI (OpenAI-compatible provider) when configured, with retries, no retry on an exhausted quota, and an offline mock fallback. Gemini is verified live by an opt-in test. Embedding model tracked per vector; dimension mismatches rejected up front. |
| **Product knowledge (deck + research → RAG)** | Tested (backend + Vitest + Playwright) | Catalogue products and discovery listings become RAG documents automatically: durable jobs after each committed store refresh and each search, plus an on-demand sync before a scoped question. Section-aware chunking with contextual headers, content-hash skip, delisted products removed, owner-only deck documents. Ask panels on deck search results and research results; citations link to the product page. |
| **Live operations UI** | Tested (Vitest + Playwright) | TanStack Query, SSE with reconnect/resume and a polling fallback, ingestion dashboard (jobs, retries, refresh history, throughput), virtualized 100k-row catalogue table with server-side sort/filter, accessible dialogs and keyboard navigation. |
| **Observability** | Tested | JSON logs with request and job ids, `/livez` and `/readyz`, Prometheus metrics (HTTP and search latency, job outcomes and duration, queue depth and age, ingestion rate, DB pool). |
| **Shopping research: query interpretation** | Tested | Deterministic parser (no LLM needed). Recognises the category, reads hard requirements and preferences, normalises units and rupee amounts, maps intended use to preferences and quality words to evidence wishes, and reports ambiguities. Requirements can be edited and are re-validated against the category schema. The optional LLM only suggests, and suggestions need confirmation. |
| **Shopping research: category schemas** | Tested | 5 categories (T-shirts, laptops, monitors, running shoes, office chairs) defined in code, with inheritance, versioning and a hash lock. Adding a category needs no migration. |
| **Shopping research: retrieval pipeline** | Tested + benchmarked | Concurrent retailers under one deadline, Postgres cache (fresh, stale and failed), results streamed over SSE as they arrive, partial failure, cancellation, idempotent persistence, price history recorded only on change, durable jobs for matching, reviews and revalidation. |
| **Shopping research: extraction, matching, ranking, reviews** | Tested | Every value stored with its source and method; guesses never count as verified. Conservative product matching with manual correction. A ranking profile per category with explanations and drawbacks. Quality is scored only from evidence. Review themes always quote the review exactly. |
| **Shopping research: retailers** | Shopify: live-tested · Flipkart: mock-tested only · Amazon: unsupported | See "Supported retailers" below. |
| **Research UI** | Tested (Vitest + Playwright) | Editable requirement chips, retailer status strip, progressive results, comparison columns that change with the category, evidence and quotes, shortlist and history. |
| **Category evaluation** | Implemented, small, draft labels | Fashion, electronics and footwear suites. The labels are mine and not independently verified, and I used them to find bugs, so they are a regression baseline, not an accuracy claim. |
| **Retrieval evaluation** | Implemented, small | `app/evaluation/` runs a deterministic harness over **3 documents and 4 queries** with the mock LLM. It is a regression check, not evidence of retrieval quality. |
| **Authentication** | Tested (backend + Vitest + Playwright) | JWT on every user-data endpoint, enforced outside development (anonymous shared account only in local dev). Registration always creates `user`. Sign-in/registration UI; token sent on every request and SSE stream. A route-walking test fails on any endpoint that is neither protected nor explicitly public. |
| **Test suite** | 441 backend (incl. 3 opt-in live) · 37 Vitest · 11 Playwright | Database tests run only against an isolated, disposable PostgreSQL (see Tests). The suite always uses the offline mock LLM, whatever `backend/.env` says; live retailer and live Gemini tests are opt-in and never part of CI. |

## Supported retailers (shopping research)

| Status | Retailer | Details |
|---|---|---|
| **Fully implemented and tested (live)** | Shopify storefronts (`shopify`) | Predictive search is live-tested against two Indian merchants with an opt-in test. The store is enabled only when robots.txt allows it. |
| **Implemented, mock-tested only** | Shopify product pages and JSON-LD reviews | The live stores answered our bot with HTTP 429, which ShopDeck honours: it waits out the cool-down and keeps the search-level data. |
| **Implemented, mock-tested only, awaiting credentials** | Flipkart Affiliate API (`flipkart_affiliate`) | Built from the published API docs. Set `FLIPKART_AFFILIATE_ID` and `FLIPKART_AFFILIATE_TOKEN`, then verify field names against a real response. |
| **Partially implemented** | Laptop discovery | The pipeline, schema and ranking are tested with fixtures and the mock storefront, but no permitted live laptop source is configured. |
| **Unsupported, awaiting approval** | Amazon India (`amazon_creators`) | Placeholder. Needs Creators API access through an approved Associates account. No scraping, by design. |

Add a store with `python -m app.discovery.admin add-shopify https://store.example --categories apparel,footwear`.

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

Registration (`POST /auth/register`, or "Create an account" in the UI)
always creates an ordinary `user`. The role is never taken from the
request, and asking for one is refused with 403. To grant roles:
- `python -m app.security.create_admin you@example.com` creates an admin;
- `python -m app.security.set_role someone@example.com researcher` grants
  `researcher`.

**Authentication.** In production (`APP_ENV` other than `development`),
every endpoint that reads or writes user data (stores, products, search,
saved items, alerts, jobs, documents, RAG, research sessions, live events)
needs a bearer token. The frontend shows a sign-in screen and sends the
token on every request. In local development without `AUTH_REQUIRED=true`,
requests without a token use a shared local account instead; you can still
sign in from the header to use a private one. Some endpoints are public by
design (health, sign-in and shared research data). See "Remaining security
issues".

### Using a real LLM

By default, grounded answers come from an offline mock that quotes the
best-matching passages. For written answers, use Gemini's free tier:

1. Go to <https://aistudio.google.com>, choose **Get API key**, then
   **Create API key**. A Gemini, ChatGPT or Claude chat subscription doesn't
   include API access; API keys are separate.
2. Add it to `backend/.env`. That file is gitignored, so never put the key
   anywhere else:
   ```
   LLM_PROVIDER=gemini
   GEMINI_API_KEY=your-key
   ```
3. Restart the API and worker. `docker compose` reads `backend/.env` too.

Defaults: `GEMINI_MODEL=gemini-flash-lite-latest` and
`GEMINI_REASONING_EFFORT=low`. In testing these answered a grounded
question in about 1.2–1.4 s. `gemini-flash-latest` took about 36 s with
reasoning on, past the 15 s request timeout (`LLM_TIMEOUT_SECONDS`), so
raise that before switching to a larger model.

How it behaves:
- **Citations are checked.** The model's citations are validated against
  the passages it was actually given, and any others are dropped.
- **Failures fall back.** If the key is missing, the request times out, or
  the free-tier quota runs out (HTTP 429, not retried), the answer comes
  from the offline mock. The UI marks it as a fallback, so nothing is
  silently passed off as the real model.
- **Free-tier privacy.** Google may use free-tier prompts to improve its
  products. Product listings are public data; enable billing in AI Studio
  before sending private uploaded documents.
- **Other providers.** For OpenAI, set `LLM_PROVIDER=openai`,
  `OPENAI_API_KEY` and `LLM_MODEL`. `DISCOVERY_QUERY_ASSISTANT=gemini` (or
  `openai`) also adds optional LLM suggestions when interpreting research
  queries; they always need your confirmation.
- **Embeddings stay local.** The local hashing embedder is unchanged, so
  switching the LLM doesn't require re-embedding anything.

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

A database created before migration `8fc555def9db` that already had users
used to stop there with `column "role" of relation "users" contains null
values` (also seen as `migrate` failing in `docker compose up`). That
migration now gives `users.role` a default of `'user'`, so such a database
upgrades directly with `alembic upgrade head`; existing accounts become
ordinary users. `tests/test_migrations.py` covers this path. Databases
already past `8fc555def9db`, and fresh installs, are unaffected.

If Postgres also warns about a **collation version mismatch**, the data
volume was created by an image built on a different C library. Once:

```bash
docker compose exec db psql -U postgres -d shopdeck -c "REINDEX DATABASE shopdeck; ALTER DATABASE shopdeck REFRESH COLLATION VERSION;"
```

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
npm run test:e2e          # Playwright: real API + worker + mock stores, on the test database

# 5. Optional: live retailer tests (real network, a few requests per store)
cd ../backend && LIVE_RETAILER_TESTS=1 pytest tests/test_discovery_live.py -v -s

#    Optional: one real Gemini call (uses GEMINI_API_KEY from backend/.env)
LIVE_LLM_TESTS=1 pytest tests/test_llm_live.py -v -s

# 6. Category evaluation suites (no database)
python -m app.evaluation.discovery_eval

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
# 0. Ask about products (documents generated from your deck / a research session)
curl -X POST http://127.0.0.1:8000/products/ask \
  -H "Content-Type: application/json" \
  -d '{"question": "Which of these is cotton and in stock?"}'
curl -X POST http://127.0.0.1:8000/discover/search/<session_id>/ask \
  -H "Content-Type: application/json" \
  -d '{"question": "What do reviewers say about sizing?"}'

# 1. Ask RAG across everything you can read (scope: all | documents | deck | research)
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

## Product knowledge: deck and research feed RAG

Before this, the RAG pipeline could only see documents someone uploaded by
hand. The deck and research modes collected detailed product data that RAG
never saw, so it had nothing useful to answer from. Now product data *is*
RAG's input:

```
store refresh commits ──outbox──> knowledge_sync_store job ──┐
discovery search / review fetch / revalidation ──> knowledge_sync_listings job ──┤
                                                                                 ▼
              app/knowledge/builder.py: one document per product or listing, in sections
                (overview · specifications with provenance · variants · description · reviews · review themes)
                                                                                 ▼
          section-aware chunks with a "<product> · <store> · <section>" header ─> embeddings ─> documents / document_chunks
                                                                                 ▼
  /products/ask (deck results) · /discover/search/{id}/ask (research results) · /ask (scope: all | documents | deck | research)
```

- **Only collected data goes in.** Missing fields are left out, not filled
  in. A spec ShopDeck inferred from free text is written as "inferred from
  the description, not verified". Duplicate reviews are left out and burst
  reviews are labelled.
- **Chunking keeps structure.** A chunk never spans two sections. Each one
  starts with a header naming the product, store and section, so a
  retrieved passage like "Price: ₹799." is still attributable. Long
  descriptions and review sets go through the same overlapping
  `TextChunker` as uploads.
- **Kept in sync.** Each document is upserted on its source row
  (`documents.product_id` / `listing_id`, unique, `ON DELETE CASCADE`). An
  unchanged product isn't re-chunked or re-embedded (content hash). Delisted
  products lose their document; removing a store removes all of its
  documents. If embedding fails, the chunks are stored for lexical search
  and retried on the next sync.
- **Fresh at question time.** A scoped question (current results) first
  syncs those products, at most 120 and cheap when nothing changed, so it
  never depends on the worker having caught up.
- **Permissions.** Deck documents are visible only to the deck's owner.
  Research listing documents are shared, like the discovery tables.
  Generated documents can't be deleted through `/documents`, because they
  would just be rebuilt (HTTP 409).
- **Existing data:** run `python -m app.knowledge.backfill` once after
  upgrading. New refreshes and searches are synced automatically.

Code: `backend/app/knowledge/`. Migration: `a3c5e7f9b1d2`. Tests:
`tests/test_knowledge_builder.py`, `tests/test_knowledge_sync.py`,
`frontend/src/components/knowledge/knowledge.test.tsx`, and both e2e specs.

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
- shopping research: [`docs/discovery.md`](docs/discovery.md);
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
- **Answer quality with a real LLM isn't measured.** The evaluation and
  every automated test use the offline mock. With Gemini, only one opt-in
  live test checks a grounded, cited answer. Free-tier rate limits are set
  by Google per project and change over time.
- **Shopping research** has its own list of limitations in
  [`docs/discovery.md`](docs/discovery.md#known-limitations). The main
  ones:
  - Shopify predictive search returns at most 10 products per query;
  - there is no live laptop source;
  - the evaluation labels haven't been independently verified;
  - the SSE event log lives in one process.
- **Large indexes are built inside migrations.** Building an index takes a
  write lock; on a large production table you would build it with
  `CREATE INDEX CONCURRENTLY` outside a transaction.

## Remaining security issues

- **Local development has an anonymous mode, on purpose.** With
  `APP_ENV=development` (the default, including `docker compose up`) and
  `AUTH_REQUIRED=false`, a request without a token acts as one shared local
  account. That is how a personal install works with no login. Anyone who
  can reach that API can use that account, so never expose a development
  install. Any other `APP_ENV`, or `AUTH_REQUIRED=true`, requires a token on
  every user-data endpoint, and the UI shows a sign-in screen.
- **Not every endpoint needs a token, by design.** Health checks,
  `/metrics`, sign-in and registration, and the shared research data
  (category schemas, retailers, listings, match decisions) are public. The
  exact list is `PUBLIC` in `tests/test_auth_enforcement.py`; that test
  fails if a new endpoint is neither protected nor on the list. Restrict
  `/metrics` at the network level.
- **The token is kept in `localStorage`.** An XSS bug in the frontend could
  read it. There's no refresh token; tokens last `JWT_EXPIRE_MINUTES`
  (default 24 h) and can't be revoked before then, except by rotating
  `JWT_SECRET_KEY`.
- **DNS rebinding: fixed.** Connections now go to the IP address that was
  validated at connect time (`_ValidatingBackend`, using an httpcore
  internal). If a future httpcore version moves that internal, only the
  earlier per-request check remains, and a test detects it
  (`fetcher.pinned`).
- **SSE tokens in the URL.** EventSource can't send headers, so the stream
  accepts `?access_token=`. Tokens in URLs can end up in proxy logs; use
  HTTPS and short-lived tokens.
- **No rate limiting** on login, registration or search.
- **Containers run as non-root, but secrets come from environment
  variables.** There's no secret manager integration.
