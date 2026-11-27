"""
Validate and normalise one attribute value against its schema.

`normalize()` is the single gate every value passes through, whatever
produced it (feed field, spec table, title regex, LLM, user edit):

  * NUMBER       quantity converted to the dimension's canonical unit and
                 bounds-checked; a bare number needs an explicit unit hint
                 (or the dimensionless `count` dimension)
  * ENUM         exactly one canonical value; text naming two different
                 values ("i5 / i7") is rejected as ambiguous
  * MULTI_ENUM   sorted list of canonical values
  * BOOLEAN      only explicit yes/no tokens
  * COMPOSITION  {"cotton": 60.0, "polyester": 40.0}; percentages must sum
                 to ~100, otherwise rejected. "premium cotton" has no
                 percentage and so is never a composition.
  * TEXT         trimmed, bounded

`verified` is True only when the method meets the attribute's
`min_verified`; an LLM guess never becomes a verified fact by being valid.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.discovery import units
from app.discovery.categories.schema import AttributeSpec, AttrType, Method

TEXT_MAX = 500

_TRUE = {"yes", "y", "true", "1", "available", "supported", "included", "present"}
_FALSE = {"no", "n", "false", "0", "not available", "not supported", "none", "absent", "not included"}

FIBRE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "organic_cotton": ("organic cotton",),
    "cotton": ("cotton",),
    "polyester": ("polyester", "poly"),
    "elastane": ("elastane", "spandex", "lycra"),
    "linen": ("linen",),
    "viscose": ("viscose", "rayon"),
    "modal": ("modal",),
    "wool": ("wool", "merino"),
    "nylon": ("nylon", "polyamide"),
    "bamboo": ("bamboo",),
    "lyocell": ("lyocell", "tencel"),
}


class InvalidValue(ValueError):
    pass


@dataclass(frozen=True)
class NormalizedValue:
    value: Any
    unit: str | None
    verified: bool
    method: Method


def phrases_for(spec: AttributeSpec) -> list[tuple[str, str]]:
    """(phrase, canonical value) pairs, longest phrase first so 'organic
    cotton' wins over 'cotton' and 'core ultra 7' over 'ultra 7'."""
    cached = _PHRASE_CACHE.get(id(spec))
    if cached is None or cached[0] is not spec:
        cached = _PHRASE_CACHE[id(spec)] = (spec, _phrases(spec))
    return cached[1]


# Specs hold dicts (unhashable), so cache by identity; specs are immutable
# module-level constants, and the stored reference keeps the id stable.
_PHRASE_CACHE: dict[int, tuple[AttributeSpec, list[tuple[str, str]]]] = {}


def _phrases(spec: AttributeSpec) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for v in spec.values:
        pairs.append((v.replace("_", " ").lower(), v))
        for ph in spec.synonyms.get(v, ()):
            pairs.append((ph.lower(), v))
    return sorted(set(pairs), key=lambda p: (-len(p[0]), p[0]))


def find_values(text: str, spec: AttributeSpec) -> list[tuple[str, int, int]]:
    """Canonical values named in `text` as whole words, non-overlapping,
    longest phrase first. Returns (value, start, end)."""
    low = (text or "").lower()
    taken: list[tuple[int, int]] = []
    hits: list[tuple[str, int, int]] = []
    for phrase, value in phrases_for(spec):
        for m in re.finditer(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", low):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            hits.append((value, m.start(), m.end()))
    return sorted(hits, key=lambda h: h[1])


def parse_composition(text: str) -> dict[str, float] | None:
    """'60% Cotton, 40% Polyester' / 'Cotton 100%' / '100% cotton'. Returns
    None unless every fibre has a percentage and they sum to 95–101."""
    low = (text or "").lower()
    fibre_alt = "|".join(sorted((re.escape(p) for ps in FIBRE_SYNONYMS.values() for p in ps), key=len, reverse=True))
    found: dict[str, float] = {}
    # Up to two qualifier words may sit between the percentage and the fibre:
    # "100% combed cotton", "60% recycled polyester".
    qual = r"(?:[a-z\-]+\s+){0,2}?"
    for m in re.finditer(rf"(\d{{1,3}}(?:\.\d+)?)\s*%\s*{qual}({fibre_alt})(?![a-z])|({fibre_alt})\s*[:\-]?\s*(\d{{1,3}}(?:\.\d+)?)\s*%", low):
        pct = float(m.group(1) or m.group(4))
        word = m.group(2) or m.group(3)
        fibre = next(k for k, ps in FIBRE_SYNONYMS.items() if word in ps)
        found[fibre] = found.get(fibre, 0.0) + pct
    if not found:
        return None
    total = sum(found.values())
    if not 95.0 <= total <= 101.0:
        return None
    return dict(sorted(found.items(), key=lambda kv: (-kv[1], kv[0])))


def normalize(spec: AttributeSpec, raw: Any, *, method: Method | str | int, unit_hint: str | None = None) -> NormalizedValue:
    method = Method.parse(method)
    verified = method >= spec.min_verified
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise InvalidValue(f"{spec.key}: empty")

    if spec.type is AttrType.NUMBER:
        value = _number(spec, raw, unit_hint)
        return NormalizedValue(value, units.CANONICAL_UNIT[spec.dimension] or None, verified, method)

    if spec.type is AttrType.ENUM:
        if isinstance(raw, str) and raw in spec.values:
            return NormalizedValue(raw, None, verified, method)
        values = {v for v, _, _ in find_values(str(raw), spec)}
        if not values:
            raise InvalidValue(f"{spec.key}: {str(raw)[:60]!r} is not one of {list(spec.values)}")
        if len(values) > 1:
            raise InvalidValue(f"{spec.key}: ambiguous {sorted(values)}")
        return NormalizedValue(values.pop(), None, verified, method)

    if spec.type is AttrType.MULTI_ENUM:
        items = raw if isinstance(raw, (list, tuple, set)) else [raw]
        values: set[str] = set()
        for item in items:
            if isinstance(item, str) and item in spec.values:
                values.add(item)
            else:
                values |= {v for v, _, _ in find_values(str(item), spec)}
        if not values:
            raise InvalidValue(f"{spec.key}: nothing recognised in {str(raw)[:60]!r}")
        return NormalizedValue(sorted(values), None, verified, method)

    if spec.type is AttrType.BOOLEAN:
        if isinstance(raw, bool):
            return NormalizedValue(raw, None, verified, method)
        token = str(raw).strip().lower()
        if token in _TRUE:
            return NormalizedValue(True, None, verified, method)
        if token in _FALSE:
            return NormalizedValue(False, None, verified, method)
        raise InvalidValue(f"{spec.key}: {token[:40]!r} is not an explicit yes/no")

    if spec.type is AttrType.COMPOSITION:
        if isinstance(raw, dict):
            comp = {str(k): float(v) for k, v in raw.items()}
            if not set(comp) <= set(spec.values) or not 95.0 <= sum(comp.values()) <= 101.0:
                raise InvalidValue(f"{spec.key}: invalid composition {comp}")
        else:
            comp = parse_composition(str(raw))
            if comp is None:
                raise InvalidValue(f"{spec.key}: no complete percentage composition in {str(raw)[:60]!r}")
        return NormalizedValue(comp, "%", verified, method)

    # TEXT
    text = re.sub(r"\s+", " ", str(raw)).strip()[:TEXT_MAX]
    return NormalizedValue(text, None, verified, method)


def _number(spec: AttributeSpec, raw: Any, unit_hint: str | None) -> float:
    if spec.dimension == "count":
        try:
            value = float(str(raw).strip().replace(",", ""))
        except ValueError:
            m = re.search(r"\d+(?:\.\d+)?", str(raw))
            if not m:
                raise InvalidValue(f"{spec.key}: no number in {str(raw)[:40]!r}") from None
            value = float(m.group(0))
    elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if not unit_hint:
            raise InvalidValue(f"{spec.key}: bare number {raw} without a unit")
        q = units.parse_quantity(str(raw), dimension=spec.dimension, default_unit=unit_hint)
        if q is None:
            raise InvalidValue(f"{spec.key}: unit {unit_hint!r} is not a {spec.dimension} unit")
        value = q.value
    else:
        q = units.parse_quantity(str(raw), dimension=spec.dimension, default_unit=unit_hint)
        if q is None:
            raise InvalidValue(f"{spec.key}: no {spec.dimension} quantity in {str(raw)[:60]!r}")
        value = q.value
    if spec.minimum is not None and value < spec.minimum or spec.maximum is not None and value > spec.maximum:
        raise InvalidValue(f"{spec.key}: {value} outside plausible range [{spec.minimum}, {spec.maximum}]")
    return value
