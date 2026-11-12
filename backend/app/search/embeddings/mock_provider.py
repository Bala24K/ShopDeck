"""
Mock and test embedding provider for unit testing, deterministic assertions,
and simulating provider errors/timeouts.
"""
from __future__ import annotations

import hashlib
import numpy as np
from app.search.embeddings.base import BaseEmbeddingProvider


class MockEmbeddingProvider(BaseEmbeddingProvider):
    """
    Produces deterministic synthetic embeddings via SHA256 hashing of tokens.
    Can be configured to simulate errors or custom dimensions.
    """

    def __init__(self, dimension: int = 256, should_fail: bool = False):
        self._dim = dimension
        self.should_fail = should_fail

    @property
    def dimension(self) -> int:
        return self._dim

    @property
    def model_id(self) -> str:
        return f"mock-sha256-{self._dim}"

    def _hash_to_vec(self, text: str) -> list[float]:
        if self.should_fail:
            raise RuntimeError("Simulated embedding provider failure")
        if not text or not text.strip():
            return [0.0] * self._dim

        # Deterministic float vector from MD5/SHA256
        vec = []
        for i in range(self._dim):
            h = hashlib.sha256(f"{text}:{i}".encode("utf-8")).digest()
            val = (int.from_bytes(h[:4], "little") % 10000) / 10000.0
            vec.append(val)
        arr = np.array(vec)
        norm = np.linalg.norm(arr)
        if norm > 0:
            arr = arr / norm
        return arr.tolist()

    def embed_query(self, text: str) -> list[float]:
        return self._hash_to_vec(text)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._hash_to_vec(t) for t in texts]
