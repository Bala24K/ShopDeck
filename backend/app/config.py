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

    # Ingestion & Chunking
    chunk_size: int = 500
    chunk_overlap: int = 80

    # LLM & RAG
    llm_provider: str = "mock"  # "mock", "openai", "gemini"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 15.0
    llm_max_retries: int = 3
    openai_api_key: str = ""
    gemini_api_key: str = ""

    # Security & Auth
    jwt_secret_key: str = "shopdeck-enterprise-rnd-secret-key-2026"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440
    auth_required: bool = False

    # CORS
    frontend_origin: str = "http://localhost:5173"


@lru_cache
def get_settings() -> Settings:
    return Settings()
