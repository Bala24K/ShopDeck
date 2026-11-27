"""
Opt-in check against the real Gemini API (uses a little free-tier quota):

    LIVE_LLM_TESTS=1 pytest tests/test_llm_live.py -v -s

Reads GEMINI_API_KEY from the environment or backend/.env. Skipped (and
reported as skipped, not passed) when not enabled or no key is set.
"""
import os
import time
from pathlib import Path

import pytest

from app.rag.llm.mock_llm import MockLLMProvider
from app.rag.llm.openai_llm import GeminiLLMProvider
from app.rag.llm.resilient_client import ResilientLLMClient
from app.rag.schemas import EvidenceSnippet


def _key() -> str:
    if os.environ.get("GEMINI_API_KEY"):
        return os.environ["GEMINI_API_KEY"]
    try:
        from dotenv import dotenv_values
        return (dotenv_values(Path(__file__).resolve().parents[1] / ".env").get("GEMINI_API_KEY") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


pytestmark = [
    pytest.mark.skipif(os.environ.get("LIVE_LLM_TESTS") != "1", reason="set LIVE_LLM_TESTS=1 to call the real Gemini API"),
    pytest.mark.skipif(not _key(), reason="GEMINI_API_KEY is not set"),
]


def test_gemini_answers_from_the_evidence_and_cites_it():
    evidence = [
        EvidenceSnippet(source_index=1, chunk_id="00000000-0000-0000-0000-000000000001", document_id="00000000-0000-0000-0000-000000000002",
                        document_title="Linen Summer Shirt", chunk_index=0, relevance_score=1.0, source_kind="catalogue_product",
                        content="Linen Summer Shirt · Nobero · Overview\nPrice: ₹1,499.\nMaterial: 100% linen.\nAvailability: in stock."),
        EvidenceSnippet(source_index=2, chunk_id="00000000-0000-0000-0000-000000000003", document_id="00000000-0000-0000-0000-000000000004",
                        document_title="Graphic Print Tee", chunk_index=0, relevance_score=0.8, source_kind="catalogue_product",
                        content="Graphic Print Tee · Nobero · Overview\nPrice: ₹599.\nMaterial: cotton blend.\nAvailability: out of stock."),
    ]
    client = ResilientLLMClient(primary_provider=GeminiLLMProvider(api_key=_key()), fallback_provider=MockLLMProvider(), max_retries=2)
    started = time.perf_counter()
    result, model, warning = client.execute_with_resilience("Which shirt is linen, and is it in stock?", evidence)
    elapsed = time.perf_counter() - started
    print(f"\nmodel={model} latency={elapsed:.2f}s warning={warning}\nanswer={result['answer']}\ncitations={result['citations']}")
    if warning and "rate limit" in warning:
        pytest.skip(f"Gemini quota/rate limit reached: {warning}")
    assert warning is None, warning
    assert model.startswith("gemini/")
    verified = ResilientLLMClient.validate_and_filter_citations(result["citations"], evidence)
    assert 1 in [c.source_index for c in verified]
    assert "linen" in result["answer"].lower()
