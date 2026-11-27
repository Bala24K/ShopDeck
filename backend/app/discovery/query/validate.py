"""
Validate a (possibly user-edited) StructuredQuery against its category
schema. Every constraint value goes through attributes.normalize(), so an
edit can't introduce an unknown attribute, an operator that makes no sense
for the type, or an implausible value.
"""
from __future__ import annotations

from app.discovery.attributes import InvalidValue, normalize
from app.discovery.categories import AttrType, Method, get_registry
from app.discovery.query.schema import Constraint, StructuredQuery

OPS_BY_TYPE = {
    AttrType.NUMBER: {"eq", "gte", "lte", "between"},
    AttrType.ENUM: {"eq", "in"},
    AttrType.MULTI_ENUM: {"contains", "in"},
    AttrType.BOOLEAN: {"is_true", "is_false"},
    AttrType.COMPOSITION: {"composition_min"},
    AttrType.TEXT: set(),
}


class QueryValidationError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def validate_structured(sq: StructuredQuery, registry=None) -> StructuredQuery:
    registry = registry or get_registry()
    errors: list[str] = []
    cat = registry.maybe(sq.category)
    if sq.category and cat is None:
        raise QueryValidationError([f"unknown category {sq.category!r}"])
    if cat is None and sq.constraints:
        raise QueryValidationError(["attribute constraints need a category"])
    if sq.budget and sq.budget.min is not None and sq.budget.max is not None and sq.budget.min > sq.budget.max:
        errors.append("budget minimum is above the maximum")
    if len(sq.constraints) > 30:
        errors.append("too many constraints (max 30)")

    cleaned: list[Constraint] = []
    for c in sq.constraints:
        spec = next((a for a in cat.attributes if a.key == c.attribute), None)
        if spec is None:
            errors.append(f"{c.attribute}: not an attribute of {cat.key}")
            continue
        if c.op not in OPS_BY_TYPE[spec.type]:
            errors.append(f"{c.attribute}: operator {c.op!r} not valid for {spec.type.value}")
            continue
        if c.hard and not spec.hard_filterable:
            errors.append(f"{c.attribute}: can only be a preference")
            continue
        try:
            value = _normalise_value(spec, c)
        except InvalidValue as exc:
            errors.append(str(exc))
            continue
        cleaned.append(c.model_copy(update={"value": value}))
    if errors:
        raise QueryValidationError(errors)
    if cat:
        sq = sq.model_copy(update={"constraints": cleaned, "schema_version": cat.version})
    return sq


def _normalise_value(spec, c: Constraint):
    if spec.type is AttrType.BOOLEAN:
        return None
    if spec.type is AttrType.NUMBER:
        if c.op == "between":
            if not isinstance(c.value, (list, tuple)) or len(c.value) != 2:
                raise InvalidValue(f"{spec.key}: between needs [low, high]")
            lo, hi = (_number(spec, v, c.unit) for v in c.value)
            if lo > hi:
                raise InvalidValue(f"{spec.key}: low > high")
            return [lo, hi]
        return _number(spec, c.value, c.unit)
    if c.op == "in":
        values = c.value if isinstance(c.value, list) else [c.value]
        return sorted({normalize(spec, v, method=Method.USER).value if spec.type is AttrType.ENUM
                       else normalize(spec, v, method=Method.USER).value[0] for v in values})
    if spec.type is AttrType.MULTI_ENUM:
        return normalize(spec, c.value, method=Method.USER).value[0]
    return normalize(spec, c.value, method=Method.USER).value


def _number(spec, value, unit):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Values in the canonical unit (what the API returns) are accepted as is.
        from app.discovery import units
        canonical = units.CANONICAL_UNIT[spec.dimension]
        if unit in (None, canonical) or spec.dimension == "count":
            v = float(value)
            if spec.minimum is not None and v < spec.minimum or spec.maximum is not None and v > spec.maximum:
                raise InvalidValue(f"{spec.key}: {v} outside plausible range [{spec.minimum}, {spec.maximum}]")
            return v
        return normalize(spec, value, method=Method.USER, unit_hint=unit).value
    return normalize(spec, value, method=Method.USER).value
