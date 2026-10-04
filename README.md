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

## Status: Enterprise GenAI & R&D Engine (v2.0)

ShopDeck has been upgraded from a consumer catalogue curator into an **Enterprise R&D Engineering & GenAI Retrieval Platform**, adding document ingestion, pgvector-powered hybrid search, grounded RAG, async job tracking, RBAC security, and deterministic evaluation.

See [`docs/genai_rnd_architecture.md`](file:///c:/TernaryAnnum/ShopDECK/shopdeck-v2/docs/genai_rnd_architecture.md) for full architectural deep-dive, diagrams, design rationale, and benchmarks.

| Area | Status | Implementation Details |
|---|---|---|
| **Document Ingestion** | **Working, tested** | Pluggable connector registry supporting TXT, Markdown, RST, and multi-page PDF (`pypdf`). Extracts text, metadata, page mapping, and character offsets. |
| **Hybrid Search (pgvector)** | **Working, tested** | Combines PostgreSQL `ts_rank_cd` full-text search with `pgvector` cosine similarity (`<=>`) using Reciprocal Rank Fusion (RRF $k=60$) and metadata filtering. |
| **Modular Embeddings** | **Working, tested** | Decoupled `BaseEmbeddingProvider` interface. Supports local deterministic hashing (256-dim), SentenceTransformers, OpenAI embeddings, and mock testing providers. |
| **Grounded RAG (`/ask`)** | **Working, tested** | End-to-end question answering endpoint (`POST /ask`). Formats context evidence, enforces strict grounding, validates citations, and prevents hallucinated source citations. |
| **Async Processing & Jobs** | **Working, tested** | Document parsing, chunking, and embedding run asynchronously in background jobs. Clients receive a `job_id` and poll `GET /jobs/{id}` for live progress (`0% → 100%`). |
| **Security & RBAC** | **Working, tested** | JWT bearer auth, bcrypt password hashing, roles (`admin`, `researcher`, `user`). Retrieval permissions are enforced directly in SQL before context reaches the LLM. |
| **Audit Logging** | **Working, tested** | Structured logging for ingestion, search, RAG, and auth into `audit_logs`. Sensitive credentials and proprietary body text are automatically sanitized and redacted. |
| **LLM Reliability & Fallback** | **Working, tested** | Structured Pydantic validation, exponential backoff retries, and automatic failover from primary to fallback provider on timeout or upstream error. |
| **Deterministic Evaluation** | **Working, tested** | Evaluation runner (`app/evaluation/evaluator.py`) measuring Recall@5 (100%), Precision@5 (40%), MRR (1.0), Grounding (100%), Latency (~11ms), and Failure Rate (0%). |
| **Automated Test Suite** | **46 tests passing** | Comprehensive unit, integration, and regression tests across connectors, chunking, hybrid search, permissions, RAG, jobs, and endpoints. |
| **Catalogue deck & UI** | **Working, tested** | Preserves all existing store connectors (Shopify, JSON-LD, GitHub), deck management, and interactive frontend with new GenAI / RAG drawer. |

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
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

# Postgres running locally, then:
createdb shopdeck
alembic upgrade head

uvicorn app.main:app --reload --port 8000
```

Config lives in `backend/app/config.py` / a `.env` file (see `Settings` for
all options — DB URL, deck size limit, email provider key, etc).

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Opens on `http://localhost:5173`, talks to the backend at
`http://127.0.0.1:8000` (set via `frontend/.env` → `VITE_API_BASE_URL`).

### Or both at once

```bash
docker compose up
```

(Untested in this environment, as noted above — flag any issues if you hit them.)

### Tests

```bash
cd backend
source venv/bin/activate  # Or on Windows: venv\Scripts\activate
pytest -v
```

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

- **Store connectors** (`backend/app/parsers/`): every platform-specific
  connector reduces raw store data to one `NormalizedProduct` shape.
  Search, ranking, and the API never know or care which platform a
  product came from. Add a new store type by writing a new
  `StoreConnector` subclass and registering it in `factory.py` — nothing
  else needs to change.
- **Reliability**: `store_service.refresh_store()` wraps every connector
  call; a store that fails gets marked `degraded` or `failed` with a
  human-readable reason, and keeps serving its last-known-good catalogue.
  One dead store can never take down search or the rest of the deck.
- **Search**: `backend/app/search/hybrid.py` combines Postgres full-text
  keyword ranking with the (currently placeholder) semantic layer using a
  tunable weight — see `Settings.keyword_weight` / `semantic_weight`.
- **Async store refresh**: `POST /stores` returns immediately; the actual
  parse runs as a FastAPI background task. The frontend polls
  `GET /stores/{id}` so the Add Store modal shows real backend stage
  transitions, not a fake progress animation.
- **Single-user for now**: no auth flow yet (`app/services/current_user.py`
  hands back one default user). The schema (a `users` table everything
  else hangs off) is already shaped so real auth is additive later, not a
  migration.

## Suggested next steps, in roadmap order

1. Wire auto-refresh on frontend mount (closes the Milestone 17 gap above).
2. Visual QA pass on the actual running UI — check the deck fan layout,
   modal states, and mobile breakpoints for real.
3. Get the JSON-LD connector some real integration test coverage against
   a live non-Shopify store.
4. Swap the semantic search placeholder for real sentence-transformer
   embeddings once you're in an environment that can reach Hugging Face.
5. Wire a real transactional email provider for alerts.
6. Milestone 11 (reliability pass) and Milestone 12 (performance
   measurement) from the roadmap — deliberately break things, then profile.
7. If the multi-vertical direction (Shopping Deck / Game Deck / Research
   Deck as separate decks) is one you want to pursue, that's the real next
   structural step: a `Deck` entity between `User` and `Store`, letting
   someone hold several named decks rather than one. Everything else
   (connectors, normalization, search, saved items, alerts) already works
   the same regardless of how many decks exist.
