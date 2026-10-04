"""
Automated unit tests for modular embedding providers.
"""
import pytest
from app.search.embeddings.hash_provider import HashEmbeddingProvider
from app.search.embeddings.mock_provider import MockEmbeddingProvider
from app.search.embeddings.factory import get_embedding_provider


def test_hash_embedding_provider():
    provider = HashEmbeddingProvider(dimension=256)
    assert provider.dimension == 256

    vec = provider.embed_query("quantum computing architecture")
    assert len(vec) == 256
    assert any(x != 0 for x in vec)

    # Empty query yields zeros
    empty_vec = provider.embed_query("")
    assert empty_vec == [0.0] * 256

    # Batch embedding
    batch = provider.embed_documents(["doc 1", "doc 2"])
    assert len(batch) == 2
    assert len(batch[0]) == 256


def test_mock_embedding_provider_deterministic():
    provider = MockEmbeddingProvider(dimension=128)
    assert provider.dimension == 128

    v1 = provider.embed_query("consistent query")
    v2 = provider.embed_query("consistent query")
    assert v1 == v2

    v3 = provider.embed_query("different query")
    assert v1 != v3


def test_mock_embedding_provider_simulated_failure():
    failing_provider = MockEmbeddingProvider(should_fail=True)
    with pytest.raises(RuntimeError, match="Simulated embedding provider failure"):
        failing_provider.embed_query("test")


def test_embedding_factory():
    p_hash = get_embedding_provider("hash")
    assert isinstance(p_hash, HashEmbeddingProvider)

    p_mock = get_embedding_provider("mock")
    assert isinstance(p_mock, MockEmbeddingProvider)
