"""
Optional LLM assistance for query interpretation.

The deterministic parser always runs first and its result stands on its
own. An assistant may only *add*:
  * a category, when the parser recognised none (then the parser re-runs
    with that category, so attributes are still parsed deterministically);
  * constraints on attributes the parser left unconstrained.

Every suggestion is validated against the category schema. Suggested
constraints arrive as preferences with `needs_confirmation=True`: they
don't filter anything until the user accepts them in the UI. Any assistant
error leaves the deterministic result unchanged.
"""
from __future__ import annotations

import json
import logging
from typing import Protocol

import httpx

from app.config import get_settings
from app.discovery.attributes import InvalidValue
from app.discovery.categories import get_registry
from app.discovery.query.parser import interpret
from app.discovery.query.schema import Constraint, StructuredQuery
from app.discovery.query.validate import QueryValidationError, validate_structured

log = logging.getLogger("shopdeck.discovery.assistant")


class QueryAssistant(Protocol):
    name: str

    def suggest(self, query: str, *, category: dict | None, categories: list[str]) -> dict:
        """Return {"category": str | None, "constraints": [{"attribute", "op", "value", "unit"?}]}."""


def assist(sq: StructuredQuery, assistant: QueryAssistant | None, registry=None) -> StructuredQuery:
    if assistant is None:
        return sq
    registry = registry or get_registry()
    cat = registry.maybe(sq.category)
    try:
        suggestion = assistant.suggest(sq.original, category=cat.to_dict() if cat else None,
                                       categories=[c.key for c in registry.leaves()])
    except Exception as exc:  # noqa: BLE001 - any assistant failure falls back to the deterministic result
        log.warning("query assistant failed: %s", exc)
        return sq.model_copy(update={"interpreter": f"{sq.interpreter} (assistant unavailable)"})

    if sq.category is None and (key := suggestion.get("category")) and registry.maybe(key) and not registry.get(key).abstract:
        sq = interpret(sq.original, registry=registry, category=key)
        sq.category_confidence = 0.6

    constrained = {c.attribute for c in sq.constraints if c.source == "query"}
    added = 0
    for raw in suggestion.get("constraints") or []:
        if not isinstance(raw, dict) or raw.get("attribute") in constrained:
            continue
        candidate = Constraint(attribute=str(raw.get("attribute")), op=raw.get("op", "eq"), value=raw.get("value"),
                               unit=raw.get("unit"), hard=False, source="llm", needs_confirmation=True)
        try:
            checked = validate_structured(sq.model_copy(update={"constraints": [candidate]}), registry)
        except (QueryValidationError, InvalidValue, ValueError):
            continue
        sq.constraints.append(checked.constraints[0])
        constrained.add(candidate.attribute)
        added += 1
    return sq.model_copy(update={"interpreter": f"{sq.interpreter}+{assistant.name}" + (f"({added})" if added else "")})


class OpenAIQueryAssistant:
    """JSON-mode chat completion. Enabled only when DISCOVERY_QUERY_ASSISTANT is
    "openai" (OPENAI_API_KEY) or "gemini" (GEMINI_API_KEY, Google's
    OpenAI-compatible endpoint). Suggestions are validated and need confirmation."""

    name = "openai"

    def __init__(self, api_key: str, model: str, timeout: float, *, base_url: str = "https://api.openai.com/v1",
                 name: str = "openai", reasoning_effort: str | None = None):
        self.api_key, self.model, self.timeout = api_key, model, timeout
        self.base_url, self.name, self.reasoning_effort = base_url.rstrip("/"), name, reasoning_effort

    def suggest(self, query: str, *, category: dict | None, categories: list[str]) -> dict:
        schema_hint = (
            [{"key": a["key"], "type": a["type"], "values": a.get("values") or None, "dimension": a.get("dimension")}
             for a in category["attributes"] if a.get("hard_filterable") or a.get("ranking")]
            if category else None
        )
        prompt = {
            "task": "Interpret a shopping request. Only use attributes and values from the schema. "
                    "Never add requirements the user did not express. Return JSON: "
                    '{"category": <one of categories or null>, "constraints": [{"attribute", "op", "value", "unit"}]}',
            "ops": ["eq", "in", "gte", "lte", "contains", "is_true", "is_false"],
            "categories": categories, "schema": schema_hint, "request": query,
        }
        body = {"model": self.model, "response_format": {"type": "json_object"}, "temperature": 0,
                "messages": [{"role": "user", "content": json.dumps(prompt)}]}
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        resp = httpx.post(f"{self.base_url}/chat/completions", headers={"Authorization": f"Bearer {self.api_key}"},
                          json=body, timeout=self.timeout)
        resp.raise_for_status()
        return json.loads(resp.json()["choices"][0]["message"]["content"])


def configured_assistant() -> QueryAssistant | None:
    s = get_settings()
    mode = getattr(s, "discovery_query_assistant", "none")
    if mode == "openai" and s.openai_api_key:
        return OpenAIQueryAssistant(s.openai_api_key, s.llm_model, s.llm_timeout_seconds)
    if mode == "gemini" and s.gemini_api_key:
        from app.rag.llm.openai_llm import GEMINI_OPENAI_BASE_URL
        return OpenAIQueryAssistant(s.gemini_api_key, s.gemini_model, s.llm_timeout_seconds,
                                    base_url=s.gemini_base_url or GEMINI_OPENAI_BASE_URL, name="gemini",
                                    reasoning_effort=s.gemini_reasoning_effort)
    return None
