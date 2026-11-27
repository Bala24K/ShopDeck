# Shopping research (query-driven discovery)

ShopDeck has two ways to find products:

- **Deck**: you add up to 8 stores. Each one's whole catalogue is pulled
  into your personal deck and searched locally (`docs/architecture.md`).
- **Research** (this document): you describe what you want. ShopDeck works
  out the category and requirements, asks suitable retailers targeted
  questions, normalises and checks what comes back, and ranks it against
  your actual requirements. It never downloads a retailer's catalogue.

Both share the HTTP client (SSRF guard, rate limits, retries), the durable
job queue, embeddings and the search index patterns. They keep separate
tables, because deck products belong to one user while retailer listings
are the same for everyone.

## Pipeline

```
"Find comfortable daily running shoes under ₹5,000"
   │ query/parser.py   deterministic, no network
   ▼
StructuredQuery  category=footwear.athletic.running_shoes, budget ≤ ₹5,000 (hard),
                 terrain=road (preference, from "daily running"), cushioning ∈ {moderate, high, max}
                 (preference), quality wish "comfort" (evidence only), keywords "daily running shoes"
   │ search.py: choose live retailers whose categories/region fit
   ▼
per retailer, in parallel, one overall deadline (12 s) and a per-retailer timeout (8 s):
   cache (Postgres)  fresh → serve · stale → serve labelled "stale" + queue a revalidation job · miss ↓
   connector.search(keywords, page)                         ← RetailerConnector
   extraction.py → attribute observations with provenance
   persistence.py → upsert listings/variants, price history on change   (one transaction per page)
   ▶ results shown now (SSE "results" event)
   product pages for specs/variants, up to 12, 4 at a time → re-extract → re-persist
   ▶ results updated
   durable jobs: product matching, review fetching (when the query asks about quality)
   ▼
ranking.py  hard requirements → match / partial / excluded, then the category's ranking profile,
            with an explanation and drawbacks per result
```

A retailer that fails or times out produces a status, never a blank page:
`ok`, `empty`, `failed`, `timeout`, `cancelled`, `awaiting_credentials`,
`blocked_by_policy` or `disabled`. Other retailers' results are unaffected.

## Category schemas

Defined in code under `backend/app/discovery/categories/defs/`, versioned,
and mirrored into the `categories` table. The current categories are:

| Category | Key attributes (role) |
|---|---|
| T-shirts (`apparel.tops.tshirt`) | composition, material, fit, GSM, neckline, sleeve, pattern; size and colour are **variant** axes |
| Laptops (`electronics.computers.laptop`) | CPU family, GPU model, RAM, storage, screen size (**identity**: a different value means a different product); refresh rate, battery, weight, OS, warranty, upgradeable RAM |
| Monitors (`electronics.displays.monitor`) | screen size, panel, resolution (identity), refresh rate |
| Running shoes (`footwear.athletic.running_shoes`) | terrain, cushioning, support, drop, weight, upper/sole material, water resistance; UK size and colour are variants |
| Office chairs (`furniture.seating.office_chair`) | lumbar support, armrests, upholstery, headrest, recline, weight capacity |

Each attribute declares:
- its type and unit dimension;
- its allowed values and synonyms;
- whether it can be a hard filter;
- its role (identity, variant or descriptive);
- the **minimum extraction method that counts as verified**. For example, shoe size must come from structured variant data, and "upgradeable RAM" must come at least from a spec table.

Children inherit their parent's attributes, use-case phrases, quality
words, review themes and ranking profile.

**Adding a category** means writing a `CategorySpec` and adding it to a
module's `CATEGORIES` list. No migration is needed. A test locks each
`key@version` to its schema hash, so editing a definition without bumping
`version` fails CI.

## Provenance and "never silently invent"

Every value lands in `attribute_observations` with:
- the original text;
- the normalised value and unit;
- its source: `variant_options`, `structured`, `spec_table`, `title`, `description` or `derived:<attribute>`;
- its method: STRUCTURED > SPEC_TABLE > TEXT > LLM;
- its confidence;
- whether it is verified;
- the extractor version and schema version.

The listing's `attrs` holds the best value per attribute.

- "Premium cotton" yields `material=cotton`, but **no composition**. A
  "100% cotton" requirement therefore stays *partial* for that listing:
  "Fabric composition not stated".
- In prose, a number is only attributed when a unit word sits next to it
  ("16GB DDR5", "512GB SSD"). Graphics memory ("RTX 4060 8GB") is not RAM.
  "(16GB/512GB SSD)" leaves RAM unknown rather than guessing.
- Two equally trusted sources that disagree leave the value unverified and
  flagged as a conflict.
- Unverified values never satisfy a hard requirement and never exclude a
  listing.
- An LLM may optionally suggest query requirements. Suggestions arrive
  unconfirmed and filter nothing until the user accepts them. LLM attribute
  extraction is **not** used.

## Hard requirements, ranking and evidence

Each hard requirement on each listing is evaluated as one of:
- `pass`: verified and satisfied;
- `fail`: verified and contradicted. The listing is **excluded** and counted, with the reason ("1 hidden: gpu model");
- `unverified`: a value exists but is below the verification bar;
- `unknown`: not stated.

A listing is a **match** only when every hard requirement passes.
Otherwise it is **partial**, and the result names what is unconfirmed. An
RTX 4050 laptop is excluded from an RTX 4060 search only when its GPU is
actually known.

Ranking (`ranking.py`) applies the category's `RankingProfile` to these
components:
- relevance: rank fusion of text and vector search over the candidates, in SQL;
- preference fit;
- quality evidence;
- value against the median of comparable results;
- freshness;
- a penalty for missing data.

Components with no data are left out of the weighting rather than counted
as zero. Every result carries the contribution of each factor and its
drawbacks.

**Quality words** ("durable", "reliable", "comfortable") are scored only
from evidence: review themes and the quality's attribute signals, such as
GSM for durability or warranty for reliability. With none, the result
says "no durability evidence". Nothing is invented.

## Reviews

Reviews come only from permitted sources. Today that means schema.org
`Review` markup a store publishes in its product-page JSON-LD, fetched by
a background job when the query mentions a quality.

- Author handles are stored only as SHA-256 hashes.
- These reviews are flagged and left out of evidence:
  - exact duplicates on the same listing;
  - the same text on a different product;
  - bursts: at least 5 reviews within 24 h that make up most of a listing's reviews.
- Themes are matched against a lexicon per category, with negation
  handling ("not comfortable" is negative; "no shrinkage" is positive).
- Every theme mention stores the exact sentence and its offsets.
  `validate_quote()` rejects anything that isn't an exact substring at
  those offsets.
- Evidence is pooled across listings of the same canonical product, and
  sample sizes are always shown.

## Product matching

Candidates are the nearest embeddings (HNSW) plus exact GTIN matches, and
trigram similarity is computed only for those. Validation is strict:

1. Brands differ: similar.
2. A verified **identity** attribute differs (16 GB vs 32 GB RAM): similar.
3. Same GTIN: same product, accepted.
4. Same brand and MPN: same product, accepted.
5. Each title has a model word the other lacks, ignoring colour and size words ("TRASKO" vs "RELTO"): similar.
6. Same brand, all identity attributes verified and equal, and similar titles: same product, **proposed**.
7. As rule 6, but a variant attribute (colour) differs: variant, proposed.

Only accepted decisions link listings to a canonical product. Proposed
ones wait for a person (`POST /discover/matches/{id}`), and the system
never overrides a person's decision. Matching runs as a durable job and
upserts in a fixed pair order, so concurrent matchers can't deadlock (a
regression test covers this).

## Price and availability history

`price_observations` is append-only, with one row per variant (or per
listing when there are no variants), written **only when the price or
availability changes**. A scheduler job, `discovery_revalidate_listings`,
re-checks due listings through the retailer's offers endpoint:

| Listing | Re-checked every |
|---|---|
| shortlisted by someone | 6 h |
| returned by a search in the last 48 h | 24 h |
| everything else | 7 days |

Intervals can be overridden per retailer. A 404 marks the listing `gone`
and keeps its history. A rate-limited check stays due for the next tick.
This is periodic revalidation, not real-time tracking: every listing shows
its "last checked" time.

## Retailer connectors

```python
class RetailerConnector:
    capabilities() -> Capabilities      # keyword_search, server-side filters, page size, pagination,
                                        # product_detail, variants, offers, reviews, requires_credentials
    configured_status() -> ConnectorStatus   # live / awaiting_credentials / disabled / blocked_by_policy
    search(SearchRequest, deadline) -> SearchPage
    get_product(ref) / get_offers(ref) / get_reviews(ref)   # optional, per capabilities
    health()
```

A search page is never "complete": nothing is inferred as removed because
it didn't appear in search results. Credentials come from environment
variables named in the retailer's policy, never from the database.

### Status per retailer

| Retailer / source | Status | Evidence |
|---|---|---|
| **Shopify storefronts** (connector `shopify`) | **Implemented and live-tested** for search | Predictive search plus product `.js`. Opt-in live test against two Indian Shopify merchants (results below). Product pages answered our bot with HTTP 429; that path is mock-tested only. |
| Shopify reviews (JSON-LD) | Implemented, mock-tested only | Depends on each store's review app publishing schema.org markup |
| **Flipkart** (connector `flipkart_affiliate`) | **Implemented but mock-tested only; awaiting credentials** | Built from the Affiliate API 1.0 documentation. Needs `FLIPKART_AFFILIATE_ID` and `FLIPKART_AFFILIATE_TOKEN`. Field names must be re-checked against a real response before the retailer is set live. |
| **Amazon India** (connector `amazon_creators`) | **Unsupported: awaiting credentials and API access** | Placeholder only. PA-API 5 is retired, and the Creators API needs an approved Associates account. No scraping fallback, by design. |
| Other marketplaces | Not implemented | Same connector interface; add a module and register it |

Website connectors are enabled only when robots.txt allows every path they
request. The check (`app/discovery/access.py`) implements RFC 9309,
including wildcards. Terms-of-service review is recorded as a manual step.

### Live verification (opt-in)

```bash
LIVE_RETAILER_TESTS=1 pytest tests/test_discovery_live.py -v -s
```

The test runs against the isolated test database. Each store gets one
robots.txt check, one predictive search and up to 2 product-page requests.
Last run, 2026-11-12:

| Store | Query | Access check | Search | Results | First result | Product pages |
|---|---|---|---|---|---|---|
| nobero.com | "Find a durable oversized cotton T-shirt under ₹1,500." | live (robots allows) | ok | 10 (all partial: material shown via derived composition; no durability evidence) | ~1.6 s | HTTP 429 + `Retry-After: 60`; honoured, the host cooled down, search-level data kept |
| campusshoes.com | "Find comfortable daily running shoes under ₹5,000." | live | ok | 10 (all match: only the budget is hard) | ~1.4 s | HTTP 429; honoured |

No live source for **laptops** was found among permitted Shopify stores.
The laptop pipeline (acceptance query B) is therefore verified only with
fixtures and the mock storefront. It would go live with Flipkart
credentials or a permitted electronics merchant.

## Adding a retailer

```bash
cd backend
python -m app.discovery.admin add-shopify https://store.example --name "Store" --categories apparel,footwear
python -m app.discovery.admin list
python -m app.discovery.admin check-access shopify:store.example
python -m app.discovery.admin add-flipkart      # awaiting_credentials until the env vars are set
python -m app.discovery.admin add-amazon        # placeholder, awaiting access
```

A Shopify store is added as `live` only if its robots.txt allows the paths
the connector uses. Otherwise it is `blocked_by_policy`, and the blocking
rule is recorded.

## API

| Method and path | Purpose |
|---|---|
| `POST /discover/interpret` `{query, category?}` | Natural language → `StructuredQuery` plus the category schema for the UI |
| `POST /discover/validate` `StructuredQuery` | Re-validate an edited query (422 with every error) |
| `GET /discover/categories`, `/discover/categories/{key}` | Category list and schema |
| `GET /discover/retailers` | Retailers, status, capabilities, access check |
| `POST /discover/search` `{query \| structured, session_id?, retailers?}` | Start a search; 202 with `session_id` |
| `GET /discover/search/{id}?sort=best\|price_asc\|price_desc\|spec_match\|newest\|availability&matches_only=` | Session plus ranked results, counts, exclusion reasons, comparison attributes |
| `GET /discover/search/{id}/events` | SSE: `retailer`, `results`, `done` (`Last-Event-ID` resume) or `snapshot` |
| `POST /discover/search/{id}/cancel` | Cancel |
| `POST /discover/search/{id}/ask` | Grounded answer (RAG) over the documents generated from this session's listings, optionally a subset (`listing_ids`). See "Product knowledge" in the README. |
| `GET /discover/sessions` | Research history (edits are kept as versions) |
| `GET/POST/DELETE /discover/shortlist` | Shortlist |
| `GET /discover/listings/{id}` | Listing with price history and every attribute observation |
| `GET /discover/listings/{id}/matches`, `POST /discover/matches/{id}` | Match decisions and manual correction |

Example:

```bash
curl -s -X POST localhost:8000/discover/interpret -H 'content-type: application/json' \
  -d '{"query": "RTX 4060 laptop with 16GB RAM, 1TB SSD, under 90000 rupees"}'
```

```json
{"query": {"category": "electronics.computers.laptop",
  "constraints": [
    {"attribute": "ram_gb", "op": "gte", "value": 16.0, "unit": "GB", "hard": true, "source": "query", "text": "16gb"},
    {"attribute": "storage_gb", "op": "gte", "value": 1024.0, "unit": "GB", "hard": true, "source": "query", "text": "1tb"},
    {"attribute": "gpu_model", "op": "eq", "value": "rtx_4060", "hard": true, "source": "query", "text": "rtx 4060"}],
  "budget": {"max": "90000", "currency": "INR", "hard": true, "currency_assumed": false},
  "keywords": "rtx 4060 laptop 16gb ram 1tb ssd", "ambiguities": [], "unparsed": []}}
```

Other example requests:
- "Find a 27-inch monitor with an IPS panel and at least 144Hz refresh rate." gives `screen_inches=27`, `panel=ips` and `refresh_hz≥144`.
- "16GB laptop" reports an ambiguity (RAM or storage?) instead of guessing.
- "laptop bag under 2000" is not a laptop. It is not interpreted as one, and the assumed rupee currency is reported.

## Evaluation

```bash
cd backend && python -m app.evaluation.discovery_eval --out ../bench/results/discovery_eval.json
```

There are three suites (fashion, electronics, footwear) covering:
- category, constraint, budget and quality-word extraction from queries;
- unit normalisation;
- attribute extraction, with **wrong values counted separately** from missing ones;
- hard-filter status (match, partial or excluded);
- product matching;
- review-theme polarity and quote attribution;
- timing and memory.

**The labels are drafts I wrote and have not been independently
verified**, and I used these suites to find and fix bugs, so they are now
a regression baseline rather than an accuracy estimate. Current results:

| Suite | Category | Constraints P/R | Attributes P/R (wrong) | Hard-filter accuracy | Matching | Review polarity |
|---|---|---|---|---|---|---|
| fashion | 8/8 | 1.0 / 1.0 | 1.0 / 1.0 (0) | 11/11 | 3/3 | 7/7 |
| electronics | 8/8 | 1.0 / 1.0 | 1.0 / 1.0 (0) | 8/9 | 4/4 | 6/6 |
| footwear | 6/6 | 1.0 / 1.0 | 1.0 / 1.0 (0) | 6/6 | 2/2 | 5/5 |

The one miss is a known limitation: "Expandable Memory: Up to 16 GB" is
not read as "upgradeable RAM: yes", so that listing stays *partial*
instead of *match*. `tests/test_discovery_eval.py` enforces these
invariants:
- no wrong values;
- no false exclusions;
- no false full matches;
- no false merges;
- every quote valid.

The first evaluation run found real bugs, all now fixed:
- "under 250 g" was read as a ₹250 budget;
- "marathon shoes" wasn't recognised as running shoes;
- organic cotton failed a cotton requirement;
- a "Processor Name" spec row didn't set the CPU family;
- "short sleeves" (plural) wasn't recognised;
- "graphic printed" was treated as ambiguous;
- two different shoe models were proposed as the same product.

A held-out set, labelled and checked by a person, is still needed before
claiming accuracy.

## Benchmarks

`bench/discovery_bench.py` uses real HTTP to local mock Shopify stores
with injected latency (30, 120 and 350 ms, plus one always returning 503).
Full method and raw data are in `bench/README.md`. Headline numbers:

| Measure | Result |
|---|---|
| Cold search over 4 retailers, total | p50 2.33 s, p95 2.45 s (bounded by the 350 ms store: 1 search + 10 product pages, 4 at a time) |
| Time to first result | p50 0.80 s, p95 0.96 s |
| Results per query | 30 (3 stores × 10, Shopify's predictive-search maximum); the failing store counted as `failed` in 24/24 searches |
| Fully cached search | p50 19 ms |
| Cache hit ratio (150 searches, 12 distinct queries, Zipf-like) | 0.933 |
| Duplicate handling | 720 listings returned in the cold run created 266 rows; the repeated workload created 0 new rows for 4,500 returned |
| Ingestion (extraction + upsert) | 89.5 listings/s, in 10-listing pages |
| Matching (background job) | 24.9 listings/s against 2,300 stored listings |
| Concurrent searches, all hitting the same 4 stores | 1 → 2.15 s, 4 → 5.97 s, 8 → 8.37 s p50 (0.47 → 0.85 searches/s) |
| Memory, one search | tracemalloc peak 1.8 MB, RSS +2.2 MB |

The concurrency curve flattens because every search hits the same mock
hosts, and the HTTP layer allows 4 connections per host. That is the
intended politeness cap toward a retailer, but I haven't isolated it with
an experiment. These are single-machine numbers against mock stores; they
are not production-scale claims.

## Security

- Retailer connectors may only contact their own host and its www variant
  (`allowed_hosts`), and redirects are checked too.
- Connections go to the IP address that was validated at connect time.
  That closes the DNS-rebinding race the deck connectors also had.
- `Retry-After` longer than we'll sleep puts the host in a cool-down
  (`HostCoolingDown`), so we never retry into a 429 storm.
- Inputs are capped:
  - query: 500 characters;
  - constraints: 30 per query;
  - retailers: 20 per request;
  - pages per retailer: 2;
  - results kept per search: 120;
  - product pages per page: 12.
- Credentials come only from environment variables and are never logged
  or stored.
- No CAPTCHA, anti-bot or authentication bypass, and no proxy rotation.
  When a store limits us, we stop and report it.

## Known limitations

- Shopify predictive search returns at most 10 products per query, with
  no pagination. Catalogue mode, which pages `/products.json`, is only
  for small stores.
- The default embedder is a character n-gram hashing vectoriser, so
  category recognition and match candidates rely on lexical overlap.
- The research event log for SSE lives in the API process. A client
  connected to a different process gets a snapshot and then polls.
- The per-host rate limit is per process. Marketplace API quotas would
  need a token bucket shared across processes before multi-worker use.
- Reviews exist only where stores publish schema.org markup. No
  marketplace reviews are available.
- No currency conversion: a price in another currency is "unknown"
  against a rupee budget.
- Matching thresholds are hand-set, and confidence values are heuristics,
  not calibrated probabilities.
