"""
OpenAI-compatible and SentenceTransformers embedding providers.
"""
from __future__ import annotations

import httpx
from app.config import get_settings
from app.search.embeddings.base import BaseEmbeddingProvider

settings = get_settings()


class OpenAIEmbeddingProvider(BaseEmbeddingProvider):
    """
    OpenAI embeddings API (e.g. text-embedding-3-small or text-embedding-ada-002).
    """

    def __init__(self, api_key: str | None = None, model: str = "text-embedding-3-small", dimension: int = 1536):
        self.api_key = api_key or settings.openai_api_key
        self.model = model
        self._dim = dimension

    @property
    def dimension(self) -> int:
        return self._dim

    @property
    def model_id(self) -> str:
        return f"openai:{self.model}:{self._dim}"

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not self.api_key:
            raise ValueError("OpenAI API key not configured for OpenAIEmbeddingProvider")
        if not texts:
            return []

        url = "https://api.openai.com/v1/embeddings"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "input": texts,
            "model": self.model,
        }
        if self.model.startswith("text-embedding-3"):
            # Without this the API returns its native size (1536 for -small),
            # which does not fit the configured vector column.
            payload["dimensions"] = self._dim
        with httpx.Client(timeout=settings.request_timeout_seconds) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()["data"]
            return [item["embedding"] for item in data]


class SentenceTransformerEmbeddingProvider(BaseEmbeddingProvider):
    """
    Local sentence-transformers embedding provider (e.g. all-MiniLM-L6-v2).
    """

    def __init__(self, model_name: str = "all-MiniLM-L6-v2"):
        self.model_name = model_name
        self._model = None
        self._dim = 384

    def _load_model(self):
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer
                self._model = SentenceTransformer(self.model_name)
                self._dim = self._model.get_sentence_embedding_dimension()
            except ImportError as exc:
                raise RuntimeError(
                    "sentence-transformers package not installed. Run: pip install sentence-transformers"
                ) from exc

    @property
    def dimension(self) -> int:
        if self._model is None:
            return self._dim
        return self._dim

    @property
    def model_id(self) -> str:
        return f"sentence-transformers:{self.model_name}:{self.dimension}"

    def embed_query(self, text: str) -> list[float]:
        self._load_model()
        vec = self._model.encode(text, normalize_embeddings=True)
        return vec.tolist()

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self._load_model()
        vecs = self._model.encode(texts, normalize_embeddings=True)
        return vecs.tolist()
