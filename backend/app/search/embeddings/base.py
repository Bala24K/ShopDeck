"""
Abstract Base Contract for Modular Embedding Providers.
Ensures embedding generation is decoupled from storage and retrieval.
"""
from __future__ import annotations

from abc import ABC, abstractmethod


class BaseEmbeddingProvider(ABC):
    """
    Contract that all embedding providers must satisfy.
    """

    @property
    @abstractmethod
    def dimension(self) -> int:
        """Embedding vector dimension."""
        raise NotImplementedError

    @property
    def model_id(self) -> str:
        """Identifies the vector space (model + dimension). Stored with every
        vector so vectors from different models are never compared."""
        return f"{type(self).__name__}:{self.dimension}"

    @abstractmethod
    def embed_query(self, text: str) -> list[float]:
        """Generates embedding for a search query string."""
        raise NotImplementedError

    @abstractmethod
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Batch generates embeddings for a collection of document texts."""
        raise NotImplementedError
