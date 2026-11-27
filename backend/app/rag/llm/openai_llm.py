"""
Grounded-answer providers speaking the OpenAI Chat Completions protocol.

One implementation, two hosts:
  * OpenAILLMProvider: api.openai.com (OPENAI_API_KEY, LLM_MODEL)
  * GeminiLLMProvider: Google's OpenAI-compatible Gemini endpoint
    (GEMINI_API_KEY from aistudio.google.com, GEMINI_MODEL)

Both ask for a JSON object {answer, citations, confidence}. Citations are
validated against the retrieved evidence afterwards (ResilientLLMClient),
so a model can't cite a source it wasn't given.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from app.config import get_settings
from app.rag.llm.base import BaseLLMProvider, LLMProviderError, LLMRateLimitError, LLMTimeoutError, LLMValidationError

logger = logging.getLogger("shopdeck.llm.openai")
settings = get_settings()

GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
OPENAI_BASE_URL = "https://api.openai.com/v1"

_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.S)


def format_evidence(evidence: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        f"[Source {item['source_index']}]: Title='{item['document_title']}'"
        + (f" (Page {item['page_number']})" if item.get("page_number") else "")
        + f"\n{item['content']}"
        for item in evidence
    )


class OpenAICompatibleLLMProvider(BaseLLMProvider):
    label = "openai-compatible"

    def __init__(self, *, api_key: str, model: str, base_url: str, timeout: float | None = None,
                 reasoning_effort: str | None = None):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout or settings.llm_timeout_seconds
        self.reasoning_effort = reasoning_effort or None

    @property
    def name(self) -> str:
        return f"{self.label}/{self.model}"

    def generate_grounded_answer(self, question: str, evidence: list[dict[str, Any]], system_instruction: str) -> dict[str, Any]:
        if not self.api_key:
            raise LLMProviderError(f"{self.label} API key not configured")

        user_prompt = (
            f"Context Documents:\n{format_evidence(evidence)}\n\nUser Question:\n{question}\n\n"
            "Respond with a JSON object containing:\n"
            '- "answer": strictly grounded answer citing sources like [Source X].\n'
            '- "citations": array of integer source numbers cited (e.g. [1, 2]).\n'
            '- "confidence": float between 0.0 and 1.0.\n'
        )
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system_instruction}, {"role": "user", "content": user_prompt}],
            "response_format": {"type": "json_object"},
            "temperature": 0.0,
        }
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort

        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(f"{self.base_url}/chat/completions", json=payload,
                                   headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"})
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(f"{self.label} timed out after {self.timeout}s") from exc
        except httpx.HTTPError as exc:
            raise LLMProviderError(f"{self.label} connection failed: {type(exc).__name__}") from exc

        if resp.status_code == 429:
            raise LLMRateLimitError(f"{self.label} rate limit or quota exceeded (HTTP 429)")
        if resp.status_code in (408, 504):
            raise LLMTimeoutError(f"{self.label} timed out: HTTP {resp.status_code}")
        if resp.status_code != 200:
            # The body can echo the request; keep only the provider's message.
            raise LLMProviderError(f"{self.label} error {resp.status_code}: {_error_message(resp)}")

        try:
            raw_text = resp.json()["choices"][0]["message"]["content"] or ""
            fenced = _FENCE.match(raw_text)
            parsed = json.loads(fenced.group(1) if fenced else raw_text)
        except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
            raise LLMValidationError(f"Invalid JSON response from {self.label}: {exc}") from exc
        if not isinstance(parsed, dict) or "answer" not in parsed:
            raise LLMValidationError("Output JSON missing required 'answer' key")
        try:
            confidence = max(0.0, min(1.0, float(parsed.get("confidence", 1.0))))
        except (TypeError, ValueError):
            confidence = 0.5
        citations = parsed.get("citations", [])
        return {
            "answer": str(parsed.get("answer", "")),
            "citations": list(citations) if isinstance(citations, list) else [],
            "confidence": confidence,
            "grounded": True,
        }


def _error_message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        body = body[0] if isinstance(body, list) and body else body
        return str((body.get("error") or {}).get("message") or body)[:200]
    except Exception:  # noqa: BLE001
        return resp.text[:200]


class OpenAILLMProvider(OpenAICompatibleLLMProvider):
    label = "openai"

    def __init__(self, api_key: str | None = None, model: str | None = None, timeout: float | None = None):
        super().__init__(api_key=settings.openai_api_key if api_key is None else api_key, model=model or settings.llm_model,
                         base_url=OPENAI_BASE_URL, timeout=timeout)


class GeminiLLMProvider(OpenAICompatibleLLMProvider):
    """Gemini through Google's OpenAI-compatible endpoint. The default model
    is a Flash-Lite alias with low reasoning effort: in testing it answered
    a grounded question in about 1.4 s, while the larger Flash alias took
    36 s with thinking on, past the 15 s request timeout."""

    label = "gemini"

    def __init__(self, api_key: str | None = None, model: str | None = None, timeout: float | None = None):
        super().__init__(api_key=settings.gemini_api_key if api_key is None else api_key, model=model or settings.gemini_model,
                         base_url=settings.gemini_base_url or GEMINI_OPENAI_BASE_URL, timeout=timeout,
                         reasoning_effort=settings.gemini_reasoning_effort)
