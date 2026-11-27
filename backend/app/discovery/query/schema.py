"""
StructuredQuery: the validated, editable interpretation of a shopping request.

Every constraint names its attribute (a key in the category schema), an
operator, a normalised value, whether it is HARD (must hold) or a
preference, and where it came from (`source`: the user's words, a use-case
phrase, an LLM suggestion, or a user edit). The original text is always kept.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

Op = Literal["eq", "in", "gte", "lte", "between", "contains", "composition_min", "is_true", "is_false"]
Source = Literal["query", "use_case", "llm", "user"]


class Constraint(BaseModel):
    attribute: str
    op: Op
    value: Any = None
    unit: str | None = None
    hard: bool = True
    weight: float = 1.0
    source: Source = "query"
    text: str | None = None              # the words it came from, for display
    needs_confirmation: bool = False     # LLM suggestion not yet accepted by the user


class Budget(BaseModel):
    min: Decimal | None = None
    max: Decimal | None = None
    currency: str = "INR"
    hard: bool = True
    text: str | None = None
    currency_assumed: bool = False       # no symbol/word given; region default used (and reported)


class QualityWish(BaseModel):
    key: str                             # Quality.key in the category schema
    text: str                            # the user's words ("durable", "good battery life")


class Ambiguity(BaseModel):
    text: str
    reason: str
    candidates: list[str] = Field(default_factory=list)


class StructuredQuery(BaseModel):
    original: str
    category: str | None = None
    category_confidence: float = 0.0
    category_alternatives: list[str] = Field(default_factory=list)
    schema_version: int | None = None
    constraints: list[Constraint] = Field(default_factory=list)
    budget: Budget | None = None
    qualities: list[QualityWish] = Field(default_factory=list)
    use_cases: list[str] = Field(default_factory=list)
    region: str | None = "IN"
    merchants: list[str] = Field(default_factory=list)          # retailer keys/names the user restricted to
    keywords: str = ""                                          # what is sent to retailer keyword search
    ambiguities: list[Ambiguity] = Field(default_factory=list)
    unparsed: list[str] = Field(default_factory=list)
    interpreter: str = "deterministic-v1"

    @field_validator("original")
    @classmethod
    def _bounded(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("query is empty")
        if len(v) > 500:
            raise ValueError("query is longer than 500 characters")
        return v

    @property
    def hard_constraints(self) -> list[Constraint]:
        return [c for c in self.constraints if c.hard and not c.needs_confirmation]

    @property
    def preferences(self) -> list[Constraint]:
        return [c for c in self.constraints if not c.hard or c.needs_confirmation]
