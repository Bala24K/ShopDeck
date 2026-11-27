"""
OpenAI-compatible LLM providers (OpenAI and Gemini) without the network:
the request each one sends, how replies are parsed, and how failures fall
back to the offline mock. No database.
"""
import json

import httpx
import pytest
import respx

from app.rag.llm.base import LLMProviderError, LLMRateLimitError, LLMTimeoutError, LLMValidationError
from app.rag.llm.mock_llm import MockLLMProvider
from app.rag.llm.openai_llm import GEMINI_OPENAI_BASE_URL, GeminiLLMProvider, OpenAILLMProvider
from app.rag.llm.resilient_client import ResilientLLMClient
from app.rag.schemas import EvidenceSnippet

GEMINI_URL = f"{GEMINI_OPENAI_BASE_URL}/chat/completions"
EVIDENCE = [{"source_index": 1, "document_title": "Linen Summer Shirt", "page_number": None,
             "content": "Linen Summer Shirt · Nobero · Overview\nPrice: ₹1,499.", "source_kind": "catalogue_product"}]


def reply(content: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"choices": [{"message": {"content": content}}]})


def gemini(**kw):
    return GeminiLLMProvider(api_key="test-key", model="gemini-flash-lite-latest", timeout=5, **kw)


@respx.mock
def test_gemini_sends_an_openai_compatible_request_to_google():
    route = respx.post(GEMINI_URL).mock(return_value=reply('{"answer": "It costs ₹1,499 [Source 1].", "citations": [1], "confidence": 0.9}'))
    out = gemini().generate_grounded_answer("What does the linen shirt cost?", EVIDENCE, "system rules")
    assert out == {"answer": "It costs ₹1,499 [Source 1].", "citations": [1], "confidence": 0.9, "grounded": True}
    req = route.calls.last.request
    assert req.headers["authorization"] == "Bearer test-key"
    body = json.loads(req.content)
    assert body["model"] == "gemini-flash-lite-latest" and body["response_format"] == {"type": "json_object"}
    assert body["temperature"] == 0.0 and body["reasoning_effort"] == "low"
    assert body["messages"][0] == {"role": "system", "content": "system rules"}
    assert "[Source 1]: Title='Linen Summer Shirt'" in body["messages"][1]["content"]
    assert "Page None" not in body["messages"][1]["content"]
    assert gemini().name == "gemini/gemini-flash-lite-latest"


@respx.mock
def test_openai_provider_uses_the_openai_host_and_no_reasoning_field():
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(return_value=reply('{"answer": "x", "citations": []}'))
    OpenAILLMProvider(api_key="sk-test", model="gpt-4o-mini").generate_grounded_answer("q", EVIDENCE, "s")
    assert "reasoning_effort" not in json.loads(route.calls.last.request.content)


@respx.mock
def test_fenced_json_and_odd_fields_are_tolerated():
    respx.post(GEMINI_URL).mock(return_value=reply('```json\n{"answer": "ok", "citations": "1", "confidence": "high"}\n```'))
    out = gemini().generate_grounded_answer("q", EVIDENCE, "s")
    assert out["answer"] == "ok" and out["citations"] == [] and out["confidence"] == 0.5


@pytest.mark.parametrize("status,body,error", [
    (429, {"error": {"message": "Resource exhausted"}}, LLMRateLimitError),
    (504, {}, LLMTimeoutError),
    (400, [{"error": {"message": "model not found"}}], LLMProviderError),
])
@respx.mock
def test_http_failures_map_to_typed_errors(status, body, error):
    respx.post(GEMINI_URL).mock(return_value=httpx.Response(status, json=body))
    with pytest.raises(error) as exc:
        gemini().generate_grounded_answer("q", EVIDENCE, "s")
    assert "test-key" not in str(exc.value)                       # the key never appears in errors


@respx.mock
def test_non_json_or_missing_answer_is_a_validation_error():
    respx.post(GEMINI_URL).mock(return_value=reply("Sure! The price is 1499."))
    with pytest.raises(LLMValidationError):
        gemini().generate_grounded_answer("q", EVIDENCE, "s")
    respx.post(GEMINI_URL).mock(return_value=reply('{"text": "no answer key"}'))
    with pytest.raises(LLMValidationError):
        gemini().generate_grounded_answer("q", EVIDENCE, "s")


@respx.mock
def test_network_timeout_is_a_timeout_error():
    respx.post(GEMINI_URL).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(LLMTimeoutError):
        gemini().generate_grounded_answer("q", EVIDENCE, "s")


def test_missing_key_fails_before_any_request():
    with pytest.raises(LLMProviderError, match="not configured"):
        GeminiLLMProvider(api_key="", model="m").generate_grounded_answer("q", EVIDENCE, "s")


def _snippets():
    return [EvidenceSnippet(source_index=1, chunk_id="00000000-0000-0000-0000-000000000001", document_id="00000000-0000-0000-0000-000000000002",
                            document_title="Linen Summer Shirt", chunk_index=0, content=EVIDENCE[0]["content"], relevance_score=1.0,
                            source_kind="catalogue_product")]


@respx.mock
def test_exhausted_quota_goes_straight_to_the_labelled_fallback():
    route = respx.post(GEMINI_URL).mock(return_value=httpx.Response(429, json={"error": {"message": "quota"}}))
    client = ResilientLLMClient(primary_provider=gemini(), fallback_provider=MockLLMProvider(name="mock-fallback-v1"),
                                max_retries=3, backoff_factor=0)
    result, model, warning = client.execute_with_resilience("What is the price?", _snippets())
    assert route.call_count == 1                                   # no retries against a spent quota
    assert model == "mock-fallback-v1" and "rate limit" in warning
    assert "₹1,499" in result["answer"]


@respx.mock
def test_transient_errors_are_retried_then_succeed():
    route = respx.post(GEMINI_URL).mock(side_effect=[httpx.Response(503, json={}), reply('{"answer": "₹1,499 [Source 1]", "citations": [1]}')])
    client = ResilientLLMClient(primary_provider=gemini(), fallback_provider=MockLLMProvider(), max_retries=3, backoff_factor=0)
    result, model, warning = client.execute_with_resilience("price?", _snippets())
    assert route.call_count == 2 and model == "gemini/gemini-flash-lite-latest" and warning is None


def test_engine_picks_the_configured_provider(monkeypatch):
    from app.rag import engine

    monkeypatch.setattr(engine.settings, "llm_provider", "gemini")
    monkeypatch.setattr(engine.settings, "gemini_api_key", "k")
    assert engine.get_default_llm_client().primary.name.startswith("gemini/")
    monkeypatch.setattr(engine.settings, "gemini_api_key", "")
    assert engine.get_default_llm_client().primary.name == "mock-grounded-v1"   # no key: offline mock


def test_query_assistant_can_use_gemini(monkeypatch):
    from app.config import get_settings
    from app.discovery.query.assistant import configured_assistant

    s = get_settings()
    monkeypatch.setattr(s, "discovery_query_assistant", "gemini")
    monkeypatch.setattr(s, "gemini_api_key", "k")
    a = configured_assistant()
    assert a.name == "gemini" and a.base_url == GEMINI_OPENAI_BASE_URL and a.model == s.gemini_model
