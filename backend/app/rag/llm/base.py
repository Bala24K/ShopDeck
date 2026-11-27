"""
Abstract Base LLM Provider contract.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class LLMProviderError(Exception):
    """Base exception for LLM provider errors."""
    pass


class LLMTimeoutError(LLMProviderError):
    """Raised when LLM provider times out."""
    pass


class LLMRateLimitError(LLMProviderError):
    """HTTP 429: rate limit or quota exhausted. Not retried: retrying a spent
    quota only adds latency; the client goes straight to the fallback."""
    pass


class LLMValidationError(LLMProviderError):
    """Raised when LLM output violates Pydantic schema validation."""
    pass


class BaseLLMProvider(ABC):
    """
    Contract for generating grounded answers given retrieved evidence snippets.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Provider name identifier."""
        raise NotImplementedError

    @abstractmethod
    def generate_grounded_answer(
        self,
        question: str,
        evidence: list[dict[str, Any]],
        system_instruction: str,
    ) -> dict[str, Any]:
        """
        Generates an answer payload containing 'answer', 'citations' (list of int source_indices),
        and 'confidence'.
        """
        raise NotImplementedError
