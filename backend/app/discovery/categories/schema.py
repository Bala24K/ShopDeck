"""
Category and attribute schema primitives.

A category is plain data, defined in code (app/discovery/categories/defs/)
so it is reviewed, versioned and tested like code. Adding a category or an
attribute is a new definition, never a database migration: listing
attributes are stored as JSONB / attribute_observations rows keyed by the
attribute `key`, validated against the schema at write time.

Children inherit their parent's attributes, use cases, qualities and review
themes and may override any of them by key (see registry.resolve()).
"""
from __future__ import annotations

import enum
from dataclasses import asdict, dataclass, field
from typing import Any


class AttrType(str, enum.Enum):
    NUMBER = "number"            # quantity in a canonical unit (dimension required)
    ENUM = "enum"                # exactly one of `values`
    MULTI_ENUM = "multi_enum"    # any subset of `values`
    BOOLEAN = "boolean"
    TEXT = "text"                # free text, never hard-filterable
    COMPOSITION = "composition"  # {"cotton": 60, "polyester": 40}, percentages summing to ~100


class Role(str, enum.Enum):
    IDENTITY = "identity"        # differs => a different product (laptop RAM, monitor size)
    VARIANT = "variant"          # differs => same product, another variant (T-shirt size, colour)
    DESCRIPTIVE = "descriptive"  # neither (care instructions, warranty)


class Method(enum.IntEnum):
    """How a value was obtained, ordered by trust. Each attribute declares
    the minimum method that counts as verified (`min_verified`)."""
    LLM = 1                  # model inference from unstructured text
    TEXT = 2                 # deterministic parse of title/description prose
    SPEC_TABLE = 3           # labelled specification table on the product page
    STRUCTURED = 4           # structured field from an API / feed / variant options
    USER = 5                 # explicit correction by a person

    @classmethod
    def parse(cls, value: "str | int | Method") -> "Method":
        if isinstance(value, Method):
            return value
        if isinstance(value, int):
            return cls(value)
        return cls[str(value).upper()]


@dataclass(frozen=True)
class AttributeSpec:
    key: str
    label: str
    type: AttrType
    dimension: str | None = None              # NUMBER: units.CANONICAL_UNIT key
    values: tuple[str, ...] = ()              # ENUM / MULTI_ENUM / COMPOSITION fibre names
    synonyms: dict[str, tuple[str, ...]] = field(default_factory=dict)  # canonical value -> phrases
    aliases: tuple[str, ...] = ()             # spec-table header names for this attribute
    hard_filterable: bool = False
    ranking: bool = False
    required: bool = False
    role: Role = Role.DESCRIPTIVE
    min_verified: Method = Method.TEXT
    higher_is_better: bool | None = None      # NUMBER: ranking direction when used as a preference
    minimum: float | None = None              # NUMBER: plausibility bounds (reject outliers)
    maximum: float | None = None

    def __post_init__(self) -> None:
        if self.type is AttrType.NUMBER and not self.dimension:
            raise ValueError(f"{self.key}: NUMBER attributes need a dimension")
        if self.type in (AttrType.ENUM, AttrType.MULTI_ENUM) and not self.values:
            raise ValueError(f"{self.key}: enum attributes need values")
        if self.type is AttrType.TEXT and self.hard_filterable:
            raise ValueError(f"{self.key}: TEXT attributes can't be hard filters")
        unknown = set(self.synonyms) - set(self.values)
        if unknown and self.type is not AttrType.BOOLEAN:
            raise ValueError(f"{self.key}: synonyms for unknown values {sorted(unknown)}")


@dataclass(frozen=True)
class Preference:
    """A soft requirement: `attribute op value`, weighted."""
    attribute: str
    op: str                   # eq | in | gte | lte | contains | true
    value: Any = None
    weight: float = 1.0


@dataclass(frozen=True)
class UseCase:
    key: str
    phrases: tuple[str, ...]
    preferences: tuple[Preference, ...]


@dataclass(frozen=True)
class ReviewTheme:
    key: str
    label: str
    positive: tuple[str, ...]
    negative: tuple[str, ...]


@dataclass(frozen=True)
class Quality:
    """A subjective quality word ("durable", "reliable", "comfortable").
    It can only be scored from evidence: review themes and/or stated
    attributes. With no evidence the result says so; nothing is invented."""
    key: str
    phrases: tuple[str, ...]
    review_themes: tuple[str, ...] = ()
    attribute_signals: tuple[Preference, ...] = ()


@dataclass(frozen=True)
class RankingProfile:
    relevance: float = 1.0        # lexical/semantic RRF relevance
    preferences: float = 1.0      # soft-preference satisfaction
    evidence: float = 0.5         # quality evidence (reviews/attributes)
    value: float = 0.5            # value for money vs comparable results
    freshness: float = 0.2
    missing_penalty: float = 0.3  # per unknown hard/preferred attribute (scaled)


@dataclass(frozen=True)
class CategorySpec:
    key: str                      # dotted path, e.g. "apparel.tops.tshirt"
    label: str
    version: int
    parent: str | None = None
    synonyms: tuple[str, ...] = ()     # phrases that identify the category in a query
    exclude: tuple[str, ...] = ()      # phrases that rule it out ("laptop bag" is not a laptop)
    search_terms: tuple[str, ...] = () # default retailer keyword(s) when the query is vague
    attributes: tuple[AttributeSpec, ...] = ()
    use_cases: tuple[UseCase, ...] = ()
    qualities: tuple[Quality, ...] = ()
    review_themes: tuple[ReviewTheme, ...] = ()
    ranking: RankingProfile | None = None
    comparison: tuple[str, ...] = ()   # attribute keys shown in comparison, in order
    abstract: bool = False             # grouping node; queries resolve to a leaf

    def to_dict(self) -> dict:
        def clean(v):
            if isinstance(v, enum.Enum):
                return v.value if not isinstance(v, enum.IntEnum) else v.name.lower()
            if isinstance(v, dict):
                return {k: clean(x) for k, x in v.items()}
            if isinstance(v, (list, tuple)):
                return [clean(x) for x in v]
            return v
        return clean(asdict(self))
