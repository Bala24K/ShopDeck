"""
Resilient LLM Client with retries, exponential backoff, fallback providers,
strict citation validation, and anti-hallucination guardrails.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from app.config import get_settings
from app.rag.llm.base import (
    BaseLLMProvider,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMValidationError,
)
from app.rag.schemas import Citation, EvidenceSnippet

logger = logging.getLogger("shopdeck.rag.reliability")
settings = get_settings()

SYSTEM_GROUNDING_PROMPT = """You are an enterprise research assistant for ShopDeck.
Strict Rules:
1. Answer the question relying ONLY on the provided context sources.
2. For each factual claim, provide the corresponding source citation like [Source 1], [Source 2].
3. DO NOT invent citations. Only cite source numbers that appear in the context.
4. If the context does not contain the answer, say "Based on the provided documents, I could not find information regarding..."
5. Do not extrapolate or fabricate unsupported claims.
6. Product sources describe real listings. Name the product when you use one, quote prices and specs exactly
   as the source gives them, and treat anything marked "not verified" as unconfirmed.
"""


class ResilientLLMClient:
    """
    Executes grounded LLM calls with fault-tolerant retry policy,
    automatic fallback provider failover, and strict citation verification.
    """

    def __init__(
        self,
        primary_provider: BaseLLMProvider,
        fallback_provider: BaseLLMProvider | None = None,
        max_retries: int | None = None,
        backoff_factor: float = 0.5,
    ):
        self.primary = primary_provider
        self.fallback = fallback_provider
        self.max_retries = max_retries if max_retries is not None else settings.llm_max_retries
        self.backoff_factor = backoff_factor

    def execute_with_resilience(
        self,
        question: str,
        evidence: list[EvidenceSnippet],
    ) -> tuple[dict[str, Any], str, str | None]:
        """
        Attempts execution on primary provider with retries.
        On persistent failure, seamlessly transitions to fallback provider.
        Returns: (raw_llm_dict, model_name_used, warning_message_if_any)
        """
        evidence_dicts = [
            {
                "source_index": e.source_index,
                "document_title": e.document_title,
                "page_number": e.page_number,
                "content": e.content,
                "source_kind": e.source_kind,
            }
            for e in evidence
        ]

        warning_msg: str | None = None

        # Try primary provider with retry logic
        attempts = 0
        last_exception: Exception | None = None

        while attempts < self.max_retries:
            attempts += 1
            try:
                result = self.primary.generate_grounded_answer(
                    question=question,
                    evidence=evidence_dicts,
                    system_instruction=SYSTEM_GROUNDING_PROMPT,
                )
                return result, self.primary.name, None
            except LLMRateLimitError as exc:
                last_exception = exc
                logger.warning("Primary LLM %s is rate limited; using the fallback without retrying", self.primary.name)
                break
            except (LLMTimeoutError, LLMProviderError, LLMValidationError) as exc:
                last_exception = exc
                logger.warning(
                    "Primary LLM attempt %d failed: %s. Retrying in %.2fs...",
                    attempts,
                    exc,
                    self.backoff_factor * (2 ** (attempts - 1)),
                )
                time.sleep(self.backoff_factor * (2 ** (attempts - 1)))
            except Exception as exc:
                last_exception = exc
                break

        # Primary failed, attempt fallback provider if configured
        if self.fallback:
            logger.warning(
                "Primary LLM %s exhausted retries (%s). Activating fallback %s...",
                self.primary.name,
                last_exception,
                self.fallback.name,
            )
            try:
                fallback_result = self.fallback.generate_grounded_answer(
                    question=question,
                    evidence=evidence_dicts,
                    system_instruction=SYSTEM_GROUNDING_PROMPT,
                )
                warning_msg = f"Primary LLM {self.primary.name} failed ({last_exception}); responded via fallback {self.fallback.name}."
                return fallback_result, self.fallback.name, warning_msg
            except Exception as fb_exc:
                logger.error("Fallback LLM also failed: %s", fb_exc)
                last_exception = fb_exc

        # Both failed: return structured graceful error without fabricating answers
        error_result = {
            "answer": f"Unable to generate answer due to upstream AI service interruption: {last_exception}. Please consult the retrieved evidence below.",
            "citations": [],
            "confidence": 0.0,
            "grounded": False,
        }
        return error_result, "service-interruption", f"LLM provider error: {last_exception}"

    @staticmethod
    def validate_and_filter_citations(
        raw_citations: list[Any],
        evidence: list[EvidenceSnippet],
    ) -> list[Citation]:
        """
        Anti-Hallucination Guardrail:
        Strictly verifies citations against the retrieved evidence set.
        Disallows the LLM from inventing fake citations.
        """
        valid_sources: dict[int, EvidenceSnippet] = {e.source_index: e for e in evidence}
        verified_citations: list[Citation] = []

        for item in raw_citations:
            # Handle int index or dict
            source_idx: int | None = None
            claim_text: str | None = None

            if isinstance(item, int):
                source_idx = item
            elif isinstance(item, dict):
                source_idx = item.get("source_index") or item.get("source_id")
                claim_text = item.get("claim")
            elif isinstance(item, str) and item.isdigit():
                source_idx = int(item)

            if source_idx is not None and source_idx in valid_sources:
                ev = valid_sources[source_idx]
                verified_citations.append(
                    Citation(
                        source_index=source_idx,
                        document_title=ev.document_title,
                        page_number=ev.page_number,
                        claim=claim_text,
                        source_kind=ev.source_kind,
                        source_uri=ev.source_uri if ev.source_kind != "upload" else None,
                        product_id=ev.product_id,
                        listing_id=ev.listing_id,
                    )
                )
            else:
                logger.warning("Stripped hallucinated/invalid source index from LLM citations: %s", item)

        return verified_citations
