"""
Mock / Local Deterministic LLM Provider.
Used for offline evaluation, unit testing, and guaranteed grounded synthesis
without external API keys or network latency.
"""
from __future__ import annotations

import re
from typing import Any
from app.rag.llm.base import BaseLLMProvider, LLMTimeoutError, LLMProviderError, LLMValidationError


class MockLLMProvider(BaseLLMProvider):
    """
    Synthesizes answers deterministically using text extraction and keyword overlap
    from provided evidence snippets. Cites only valid evidence source indices.
    """

    def __init__(
        self,
        name: str = "mock-grounded-v1",
        simulate_timeout: bool = False,
        simulate_error: bool = False,
        simulate_bad_schema: bool = False,
    ):
        self._name = name
        self.simulate_timeout = simulate_timeout
        self.simulate_error = simulate_error
        self.simulate_bad_schema = simulate_bad_schema

    @property
    def name(self) -> str:
        return self._name

    def generate_grounded_answer(
        self,
        question: str,
        evidence: list[dict[str, Any]],
        system_instruction: str,
    ) -> dict[str, Any]:
        if self.simulate_timeout:
            raise LLMTimeoutError("Mock provider simulated timeout after 15.0s")
        if self.simulate_error:
            raise LLMProviderError("Mock provider simulated upstream 500 error")
        if self.simulate_bad_schema:
            return {"malformed": True}  # Invalid schema

        if not evidence:
            return {
                "answer": "Based on the provided documents, I could not find information regarding this question.",
                "citations": [],
                "confidence": 0.0,
                "grounded": False,
            }

        # Tokenize question
        q_tokens = set(re.findall(r"\w+", question.lower()))
        # Filter stop words
        stop_words = {"what", "is", "the", "are", "how", "does", "in", "of", "and", "a", "to", "for", "on", "with"}
        key_tokens = q_tokens - stop_words

        matching_snippets: list[tuple[int, str, float]] = []

        for item in evidence:
            s_idx = item["source_index"]
            content = item["content"]
            c_lower = content.lower()
            overlap = sum(1 for tok in key_tokens if tok in c_lower)
            if overlap > 0:
                matching_snippets.append((s_idx, content, overlap))

        matching_snippets.sort(key=lambda x: x[2], reverse=True)

        if not matching_snippets:
            return {
                "answer": "Based on the provided documents, I could not find information regarding this question.",
                "citations": [],
                "confidence": 0.0,
                "grounded": False,
            }

        # Synthesize answer from top matching snippets
        answer_parts = []
        cited_indices = []

        by_index = {item["source_index"]: item for item in evidence}
        for s_idx, content, score in matching_snippets[:3]:
            item = by_index[s_idx]
            product = item.get("source_kind", "upload") != "upload"
            if product:
                # Product chunks: first line is the contextual header
                # ("<product> · <store> · <section>"); facts are one per line.
                body = content.split("\n", 1)[1] if "\n" in content else content
                sentences = [s.strip() for s in re.split(r"(?<=[.?!])\s+|\n+", body) if s.strip()]
            else:
                sentences = [s.strip() for s in re.split(r"(?<=[.?!])\s+", content) if s.strip()]
            relevant_sentences = [s for s in sentences if any(tok in s.lower() for tok in key_tokens)]
            if not relevant_sentences:
                relevant_sentences = sentences[:2]
            snippet_summary = " ".join(relevant_sentences[:3])
            if product:
                snippet_summary = f"{item['document_title']}: {snippet_summary}"
            answer_parts.append(f"{snippet_summary} [Source {s_idx}]")
            cited_indices.append(s_idx)

        answer = " ".join(answer_parts)
        confidence = min(1.0, 0.6 + (0.1 * len(cited_indices)))

        return {
            "answer": answer,
            "citations": cited_indices,
            "confidence": round(confidence, 2),
            "grounded": True,
        }
