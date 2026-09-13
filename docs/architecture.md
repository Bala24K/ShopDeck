# Architecture

## Store connectors

Every store platform gets its own `StoreConnector` subclass in
`backend/app/parsers/`. The contract (`app/parsers/base.py`) is narrow on
purpose:

```
StoreConnector
    .check()          -> cheap reachability + platform detection
    .fetch_products()  -> list[NormalizedProduct]
```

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

## Reliability

`store_service.refresh_store()` is where the roadmap's "one broken store
must never crash the app" rule is actually enforced. Every connector call
is wrapped:

```python
try:
    normalized_products = connector.fetch_products(...)
    ...
except StoreUnavailable as exc:
    store.status = DEGRADED if store.last_refresh_succeeded_at else FAILED
    store.status_detail = f"Temporarily unavailable: {exc}"
except Exception as exc:
    store.status = DEGRADED if store.last_refresh_succeeded_at else FAILED
    store.status_detail = f"Unexpected error during refresh: {exc}"
```

A store that's failed before but has a good cached catalogue keeps
serving that catalogue (`DEGRADED`) rather than disappearing from search.
A store that's never worked shows `FAILED` with a real reason, not a
generic 500. This is exercised directly in
`test_unreachable_store_fails_without_crashing`.

Individual malformed products get the same treatment one level down —
`_safe_normalize()` in each connector catches parsing errors per-product
so one garbage listing doesn't abort parsing the other 249.

## Search

Two layers, combined in `app/search/hybrid.py`:

1. **Keyword** (`app/search/keyword.py`) — Postgres `ts_rank_cd` full-text
   search over name/brand/description, with an `ILIKE` fallback so
   partial/substring matches aren't lost. This is the real, working layer.
2. **Semantic** (`app/search/semantic.py`) — see the README's caveat.
   Currently a character n-gram hashing embedder standing in for a real
   sentence-transformer model, behind an `embed_text(str) -> list[float]`
   interface designed so the swap is contained to one file.

Scores combine as `keyword_weight * kw_score + semantic_weight *
sem_score`, both configurable in `app/config.py`. The keyword layer casts
a wide net (top ~200 candidates) and the semantic layer re-ranks that
pool, rather than scoring the whole catalogue on every keystroke.

## Async store refresh

`POST /stores` creates the `Store` row and returns immediately with
status `pending`; the actual parse runs via FastAPI `BackgroundTasks`
(`store_service.refresh_store_in_background`, which opens its own DB
session since the request-scoped one closes when the response is sent).
The frontend polls `GET /stores/{id}` to drive the Add Store modal's
progress display — every stage shown is a real status the backend was
actually in, not a scripted delay.

## Data model

See `backend/app/models/` — `Store` / `StoreRefresh` (audit trail of
every refresh attempt, powering the reliability UI), `Product` /
`ProductVariant` / `Tag`, `SavedProduct`, `Alert`. A `User` table exists
even though there's no auth flow yet (`app/services/current_user.py`
hands back one default user) — so multi-user support later is additive,
not a schema migration.
