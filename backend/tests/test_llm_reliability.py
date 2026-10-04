"""
Automated unit tests for LLM reliability: timeouts, retries, fallback switching,
and structured error reporting.
"""
import uuid
import pytest
from app.rag.llm.mock_llm import MockLLMProvider
from app.rag.llm.resilient_client import ResilientLLMClient
from app.rag.schemas import EvidenceSnippet


def make_evidence():
    return [
        EvidenceSnippet(
            source_index=1,
            chunk_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            document_title="Architecture Spec",
            chunk_index=0,
            content="Microservice resiliency requires circuit breakers and fallback providers.",
            relevance_score=0.95,
        )
    ]


def test_fallback_activation_on_primary_failure():
    primary = MockLLMProvider(name="failing-primary", simulate_error=True)
    fallback = MockLLMProvider(name="backup-provider")

    client = ResilientLLMClient(
        primary_provider=primary,
        fallback_provider=fallback,
        max_retries=2,
        backoff_factor=0.01,
    )

    ev = make_evidence()
    res, model_used, warning = client.execute_with_resilience("What is required for resiliency?", ev)

    assert model_used == "backup-provider"
    assert warning is not None
    assert "failing-primary" in warning
    assert "Microservice resiliency" in res["answer"]


def test_fallback_activation_on_primary_timeout():
    primary = MockLLMProvider(name="timeout-primary", simulate_timeout=True)
    fallback = MockLLMProvider(name="backup-provider")

    client = ResilientLLMClient(
        primary_provider=primary,
        fallback_provider=fallback,
        max_retries=2,
        backoff_factor=0.01,
    )

    ev = make_evidence()
    res, model_used, warning = client.execute_with_resilience("Explain circuit breakers", ev)

    assert model_used == "backup-provider"
    assert "timeout" in warning.lower()
    assert res["grounded"] is True


def test_total_provider_failure_returns_useful_structured_error():
    primary = MockLLMProvider(name="dead-primary", simulate_error=True)
    fallback = MockLLMProvider(name="dead-fallback", simulate_error=True)

    client = ResilientLLMClient(
        primary_provider=primary,
        fallback_provider=fallback,
        max_retries=1,
        backoff_factor=0.01,
    )

    ev = make_evidence()
    res, model_used, warning = client.execute_with_resilience("Explain circuit breakers", ev)

    assert model_used == "service-interruption"
    assert res["grounded"] is False
    assert res["confidence"] == 0.0
    assert "interruption" in res["answer"].lower()
    # Does NOT invent answers
    assert len(res["citations"]) == 0
