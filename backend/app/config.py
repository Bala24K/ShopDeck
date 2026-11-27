"""
Central configuration for ShopDeck backend.

Everything environment-specific (DB connection, deck size limit, email
provider keys) lives here so the rest of the app never hardcodes it.
"""
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Database
    database_url: str = "postgresql+psycopg2://postgres:shopdeck@localhost:5432/shopdeck"

    # Product rules
    max_stores_per_deck: int = 8
    refresh_stale_after_hours: int = 12

    # HTTP behaviour for outbound store requests
    request_timeout_seconds: float = 10.0
    request_user_agent: str = "ShopDeckBot/0.1 (+personal catalogue tool; respects robots.txt)"
    max_products_per_store: int = 500

    # Store refresh safety (see docs/architecture.md, "Refresh reliability").
    #
    # Shrink guard: a *complete* fetch that would deactivate more than this
    # fraction of a store's currently-active products is not applied; the
    # run is recorded as PARTIAL and the old catalogue stays active. Between
    # refreshes that are hours apart, ordinary catalogue churn removes a
    # small share of products; losing more than half in one go is far more
    # often a broken fetch (storefront redesign, geo/bot block page,
    # pagination change) than a real clear-out. 0.5 is a deliberately
    # conservative starting point, not a measured constant; 1.0 disables it.
    refresh_shrink_guard_ratio: float = 0.5
    # Catalogues smaller than this are exempt: going from 4 products to 1 is
    # plausible for a tiny store and a ratio is meaningless at that size.
    refresh_shrink_guard_min_products: int = 10
    # A refresh that has held the store's claim longer than this is presumed
    # dead (process crash, killed thread) and may be taken over. Must exceed
    # the longest legitimate refresh: the JSON-LD crawl alone can take up to
    # 300 pages x request_timeout_seconds (~50 min worst case). A stale
    # holder that wakes up later is fenced out at write time anyway.
    refresh_claim_timeout_minutes: int = 60

    # Durable job queue (app/jobs/). Delivery is at-least-once.
    job_lease_seconds: int = 60          # a worker must renew its lease within this window
    job_default_max_attempts: int = 5
    job_backoff_base_seconds: float = 5.0  # retry n waits ~base * 2**(n-1), with jitter
    job_backoff_cap_seconds: float = 600.0
    worker_poll_interval_seconds: float = 1.0
    worker_heartbeat_seconds: float = 5.0
    max_upload_bytes: int = 20 * 1024 * 1024

    # Outbound fetching (app/parsers/http.py)
    allow_private_network_fetch: bool = False  # SSRF guard off: tests / local dev stores only
    http_max_retries: int = 2                  # retries for 429 / 502-504 / transport errors
    http_retry_base_seconds: float = 0.5
    http_retry_max_sleep_seconds: float = 30.0  # a longer Retry-After is reported, not slept through
    http_rate_limit_per_host: float = 5.0       # requests/second, token bucket per host (per process)
    http_rate_limit_burst: int = 10
    http_max_concurrency_per_host: int = 4
    jsonld_crawl_concurrency: int = 4

    # Ingestion write path: "bulk" (set-based, default) or "orm" (original row-by-row; benchmark baseline)
    ingest_write_path: str = "bulk"
    ingest_batch_size: int = 500

    # Email (transactional provider e.g. Resend/Postmark/SES). Left blank in
    # dev — alerts are still recorded, just not actually sent, until this is
    # configured.
    email_provider_api_key: str = ""
    email_from_address: str = "alerts@shopdeck.local"

    # Search & Embeddings
    keyword_weight: float = 0.7
    semantic_weight: float = 0.3
    embedding_provider: str = "hash"  # "hash", "sentence_transformers", "openai"
    embedding_dimension: int = 256
    hybrid_rrf_k: int = 60
    # Products found ONLY by vector similarity must reach this cosine similarity.
    # A heuristic for the hashing embedder (not a tuned value): it keeps nonsense
    # queries from returning arbitrary nearest neighbours.
    product_semantic_min_similarity: float = 0.35

    # Ingestion & Chunking
    chunk_size: int = 500
    chunk_overlap: int = 80

    # LLM & RAG
    llm_provider: str = "mock"  # "mock", "openai", "gemini" (falls back to mock when the key is missing)
    llm_model: str = "gpt-4o-mini"  # OpenAI model
    llm_timeout_seconds: float = 15.0
    llm_max_retries: int = 3
    openai_api_key: str = ""
    gemini_api_key: str = ""          # from aistudio.google.com ("Get API key"); keep it in backend/.env only
    gemini_model: str = "gemini-flash-lite-latest"
    gemini_reasoning_effort: str = "low"   # "none" | "low" | "medium" | "high"; higher is slower
    gemini_base_url: str = ""         # default: Google's OpenAI-compatible endpoint

    # Discovery (query-driven retailer search; app/discovery)
    # Optional LLM help for query interpretation: "none", "openai" or "gemini". The
    # deterministic parser always runs; suggestions need user confirmation.
    discovery_query_assistant: str = "none"
    discovery_search_deadline_seconds: float = 12.0   # whole fan-out, all retailers
    discovery_retailer_timeout_seconds: float = 8.0    # one retailer's search
    discovery_max_retailers: int = 8                    # retailers per search
    discovery_max_pages: int = 2                        # pages per retailer per search
    discovery_page_size: int = 20
    discovery_max_results: int = 120                    # listings kept per search
    discovery_cache_fresh_seconds: int = 900            # serve without refetching
    discovery_cache_stale_seconds: int = 86_400         # serve labelled stale, revalidate in background
    discovery_detail_fetch_limit: int = 12              # product pages fetched per search for specs
    discovery_detail_concurrency: int = 4               # parallel product-page fetches per retailer
    discovery_review_fetch_limit: int = 5               # review fetches queued per retailer page when the query asks about quality
    discovery_revalidate_batch: int = 50               # listings re-checked per scheduler tick
    discovery_revalidate_interval_seconds: int = 3600   # time between ticks
    # Opt-in live connector tests (tests/test_discovery_live.py).
    live_retailer_tests: bool = False

    # Deployment
    # "development" allows the built-in JWT secret; anything else requires a
    # real one (see app/security/startup.py).
    app_env: str = "development"
    # Comma-separated list of allowed browser origins (no wildcard).
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8080"

    # Security & Auth
    # Self-registration always creates role "user". Other roles are granted
    # from the command line: `python -m app.security.set_role` (any role) or
    # `python -m app.security.create_admin` (admin).
    jwt_secret_key: str = "shopdeck-enterprise-rnd-secret-key-2026"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440
    # Development only: when False, requests without a token act as one
    # shared local default user (a personal install with no login). Outside
    # development (APP_ENV != "development") a token is ALWAYS required,
    # whatever this says; see app/security/startup.auth_enforced.
    auth_required: bool = False

    # CORS
    frontend_origin: str = "http://localhost:5173"


@lru_cache
def get_settings() -> Settings:
    return Settings()
