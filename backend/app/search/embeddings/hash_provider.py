"""
Character n-gram hashing embedding provider.
Deterministic, ultra-fast, local, and zero-network required.
"""
from __future__ import annotations

import numpy as np
from sklearn.feature_extraction.text import HashingVectorizer
from app.search.embeddings.base import BaseEmbeddingProvider

DEFAULT_DIMENSION = 256


class HashEmbeddingProvider(BaseEmbeddingProvider):
    def __init__(self, dimension: int = DEFAULT_DIMENSION):
        self._dim = dimension
        self._vectorizer = HashingVectorizer(
            n_features=dimension,
            analyzer="char_wb",
            ngram_range=(3, 5),
            norm="l2",
            alternate_sign=False,
        )

    @property
    def dimension(self) -> int:
        return self._dim

    @property
    def model_id(self) -> str:
        return f"hashing-char_wb-3to5-{self._dim}"

    def embed_query(self, text: str) -> list[float]:
        if not text or not text.strip():
            return [0.0] * self._dim
        vec = self._vectorizer.transform([text])
        return vec.toarray()[0].tolist()

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        cleaned = [t if (t and t.strip()) else " " for t in texts]
        vecs = self._vectorizer.transform(cleaned)
        return vecs.toarray().tolist()
