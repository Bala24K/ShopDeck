"""
Factory for creating and resolving configured embedding providers.
Allows seamless switching between Hash (local default), SentenceTransformers, OpenAI, or Mock.
"""
from __future__ import annotations

from functools import lru_cache
from app.config import get_settings
from app.search.embeddings.base import BaseEmbeddingProvider
from app.search.embeddings.hash_provider import HashEmbeddingProvider
from app.search.embeddings.mock_provider import MockEmbeddingProvider
from app.search.embeddings.openai_provider import OpenAIEmbeddingProvider, SentenceTransformerEmbeddingProvider

settings = get_settings()


# Dimension of the pgvector columns (document_chunks.embedding,
# products.embedding). Changing it needs a migration AND re-embedding, so a
# provider that produces anything else is rejected up front.
VECTOR_DIMENSION = 256


class EmbeddingConfigurationError(RuntimeError):
    pass


def get_embedding_provider(name: str | None = None) -> BaseEmbeddingProvider:
    provider = _build_provider(name)
    if (name or settings.embedding_provider).lower().strip() != "mock" and provider.dimension != VECTOR_DIMENSION:
        raise EmbeddingConfigurationError(
            f"Embedding provider {provider.model_id!r} produces {provider.dimension}-dimensional vectors but the "
            f"database stores vector({VECTOR_DIMENSION}). Set EMBEDDING_DIMENSION={VECTOR_DIMENSION} (OpenAI "
            "text-embedding-3 models support this), or migrate the vector columns and re-embed."
        )
    return provider


@lru_cache
def _build_provider(name: str | None = None) -> BaseEmbeddingProvider:
    provider_name = (name or settings.embedding_provider).lower().strip()

    if provider_name == "hash":
        return HashEmbeddingProvider(dimension=settings.embedding_dimension)
    elif provider_name in ("sentence_transformers", "sentence_transformer", "local_transformer"):
        return SentenceTransformerEmbeddingProvider()
    elif provider_name == "openai":
        return OpenAIEmbeddingProvider(api_key=settings.openai_api_key, dimension=settings.embedding_dimension)
    elif provider_name == "mock":
        return MockEmbeddingProvider(dimension=settings.embedding_dimension)
    else:
        # Default fallback
        return HashEmbeddingProvider(dimension=settings.embedding_dimension)
