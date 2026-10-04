"""
OpenAI LLM provider using Chat Completions API with strict system grounding.
"""
from __future__ import annotations

import json
import logging
from typing import Any
import httpx

from app.config import get_settings
from app.rag.llm.base import BaseLLMProvider, LLMTimeoutError, LLMProviderError, LLMValidationError

logger = logging.getLogger("shopdeck.llm.openai")
settings = get_settings()


class OpenAILLMProvider(BaseLLMProvider):
    def __init__(self, api_key: str | None = None, model: str | None = None, timeout: float | None = None):
        self.api_key = api_key or settings.openai_api_key
        self.model = model or settings.llm_model
        self.timeout = timeout or settings.llm_timeout_seconds

    @property
    def name(self) -> str:
        return f"openai/{self.model}"

    def generate_grounded_answer(
        self,
        question: str,
        evidence: list[dict[str, Any]],
        system_instruction: str,
    ) -> dict[str, Any]:
        if not self.api_key:
            raise LLMProviderError("OpenAI API key not configured")

        evidence_str = "\n\n".join(
            f"[Source {item['source_index']}]: Title='{item['document_title']}' (Page {item.get('page_number', 'N/A')})\n{item['content']}"
            for item in evidence
        )

        user_prompt = f"""Context Documents:\n{evidence_str}\n\nUser Question:\n{question}\n\nRespond with a JSON object containing:
- "answer": strictly grounded answer citing sources like [Source X].
- "citations": array of integer source numbers cited (e.g. [1, 2]).
- "confidence": float between 0.0 and 1.0.
"""

        messages = [
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": user_prompt},
        ]

        url = "https://api.openai.com/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "temperature": 0.0,
        }

        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, headers=headers, json=payload)
                if resp.status_code == 408 or resp.status_code == 504:
                    raise LLMTimeoutError(f"OpenAI timed out: HTTP {resp.status_code}")
                if resp.status_code != 200:
                    raise LLMProviderError(f"OpenAI error {resp.status_code}: {resp.text}")

                data = resp.json()
                raw_text = data["choices"][0]["message"]["content"]
                parsed = json.loads(raw_text)

                if "answer" not in parsed:
                    raise LLMValidationError("Output JSON missing required 'answer' key")

                return {
                    "answer": str(parsed.get("answer", "")),
                    "citations": list(parsed.get("citations", [])),
                    "confidence": float(parsed.get("confidence", 1.0)),
                    "grounded": True,
                }
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(f"OpenAI connection timed out: {exc}") from exc
        except (json.JSONDecodeError, KeyError) as exc:
            raise LLMValidationError(f"Invalid JSON response from OpenAI: {exc}") from exc
        except Exception as exc:
            if isinstance(exc, (LLMTimeoutError, LLMValidationError, LLMProviderError)):
                raise
            raise LLMProviderError(f"OpenAI call failed: {exc}") from exc
