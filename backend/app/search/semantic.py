"""
Semantic embedding layer (Search Layer 3 in the roadmap).

*** IMPORTANT / HONEST LIMITATION ***
This sandbox environment can't reach huggingface.co (only PyPI/GitHub
domains are network-reachable here), so a real pretrained sentence-
transformer model can't be downloaded in this environment. What's
implemented below is a character n-gram hashing embedder — it catches
typos, plurals, and partial-word overlap, but it does NOT understand
synonyms or meaning ("hoodie" won't match "pullover"). That's a
genuinely different, weaker capability than the roadmap's Layer 3.

The fix is a one-file swap, not a redesign: everything else (Product.
embedding column, ingest-time call in store_service, hybrid ranking)
only depends on `embed_text(str) -> list[float]` returning a fixed-size
vector. In a real deployment with model-hub access:

    pip install sentence-transformers
    from sentence_transformers import SentenceTransformer
    _model = SentenceTransformer("all-MiniLM-L6-v2")
    def embed_text(text: str) -> list[float]:
        return _model.encode(text, normalize_embeddings=True).tolist()

...and every embedding already stored gets recomputed on next refresh.
Nothing upstream needs to change.
"""
from __future__ import annotations

import numpy as np
from sklearn.feature_extraction.text import HashingVectorizer

EMBEDDING_DIM = 256
# Identifies the vector space. Stored next to every product embedding so a
# model change can be detected (vectors from different models are not
# comparable) and so the ingestion content hash changes with the model.
EMBEDDING_MODEL = "hashing-char_wb-3to5-256-v1"

_vectorizer = HashingVectorizer(
    n_features=EMBEDDING_DIM,
    analyzer="char_wb",
    ngram_range=(3, 5),
    norm="l2",
    alternate_sign=False,
)


def embed_text(text: str) -> list[float]:
    if not text or not text.strip():
        return [0.0] * EMBEDDING_DIM
    vec = _vectorizer.transform([text])
    return vec.toarray()[0].tolist()


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Batch form of embed_text: one vectorizer call for the whole batch."""
    if not texts:
        return []
    cleaned = [t if t and t.strip() else " " for t in texts]
    return _vectorizer.transform(cleaned).toarray().tolist()


def cosine_similarity(a: list[float], b: list[float]) -> float:
    va, vb = np.array(a), np.array(b)
    denom = np.linalg.norm(va) * np.linalg.norm(vb)
    if denom == 0:
        return 0.0
    return float(np.dot(va, vb) / denom)
