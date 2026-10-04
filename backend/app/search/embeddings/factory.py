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


@lru_cache
def get_embedding_provider(name: str | None = None) -> BaseEmbeddingProvider:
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
