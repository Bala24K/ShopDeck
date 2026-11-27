"""
Evaluate constraints against a listing's attributes.

`attrs` is a listing's attribute summary:
    {"gpu_model": {"v": "rtx_4060", "verified": true, "m": "spec_table"}, ...}

Outcomes per constraint
  pass        verified value satisfies it
  fail        verified value contradicts it          -> listing EXCLUDED
  unverified  a value exists but below the attribute's verification bar
              (e.g. an LLM guess, or "premium cotton" for a composition)
  unknown     no value at all

A listing is a `match` only if every hard constraint passes, `excluded` if
any fails, otherwise `partial` (with the unknown/unverified ones named).
Weak evidence never excludes and never qualifies: an RTX 4050 laptop is
excluded from an RTX 4060 search only when its GPU is actually known.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from app.discovery.query.schema import Budget, Constraint

Outcome = Literal["pass", "fail", "unverified", "unknown"]
Status = Literal["match", "partial", "excluded"]


@dataclass
class ConstraintResult:
    constraint: Constraint
    outcome: Outcome
    observed: Any = None
    detail: str = ""

    def to_dict(self) -> dict:
        return {"attribute": self.constraint.attribute, "op": self.constraint.op, "value": self.constraint.value,
                "hard": self.constraint.hard, "outcome": self.outcome, "observed": self.observed, "detail": self.detail}


@dataclass
class Evaluation:
    status: Status
    results: list[ConstraintResult] = field(default_factory=list)
    budget: Outcome | None = None

    @property
    def missing(self) -> list[str]:
        return [r.constraint.attribute for r in self.results if r.constraint.hard and r.outcome in ("unknown", "unverified")]

    @property
    def failed(self) -> list[str]:
        return [r.constraint.attribute for r in self.results if r.constraint.hard and r.outcome == "fail"]


def satisfies(op: str, wanted: Any, observed: Any) -> bool:
    # A list for a single-valued attribute is the set of variant values on
    # offer (sizes, colours): it satisfies eq/in when the wanted value is offered.
    if isinstance(observed, list) and op in ("eq", "in"):
        wanted_set = set(wanted) if op == "in" else {wanted}
        return bool(wanted_set & set(observed))
    if isinstance(observed, list) and op in ("gte", "lte", "between"):
        return any(satisfies(op, wanted, o) for o in observed)
    if op == "eq":
        return observed == wanted
    if op == "in":
        return observed in (wanted or [])
    if op == "gte":
        return isinstance(observed, (int, float)) and observed >= wanted
    if op == "lte":
        return isinstance(observed, (int, float)) and observed <= wanted
    if op == "between":
        lo, hi = wanted
        return isinstance(observed, (int, float)) and lo <= observed <= hi
    if op == "contains":
        items = observed if isinstance(observed, list) else [observed]
        return any(o == wanted or (isinstance(o, str) and isinstance(wanted, str) and o.endswith("_" + wanted)) for o in items)
    if op == "composition_min":
        # {"cotton": 100} => at least 100% cotton; a qualified fibre counts as
        # its base fibre ("organic_cotton" is cotton), not the other way round.
        if not isinstance(observed, dict):
            return False
        share = lambda k: sum(v for f, v in observed.items() if f == k or f.endswith("_" + k))
        return all(share(k) >= v - 0.5 for k, v in wanted.items())
    if op == "is_true":
        return observed is True
    if op == "is_false":
        return observed is False
    raise ValueError(f"unknown op {op}")


def evaluate_constraint(c: Constraint, attrs: dict) -> ConstraintResult:
    entry = attrs.get(c.attribute)
    if not entry or entry.get("v") is None:
        return ConstraintResult(c, "unknown", detail=f"{c.attribute} not stated")
    observed = entry["v"]
    ok = satisfies(c.op, c.value, observed)
    if not entry.get("verified"):
        return ConstraintResult(c, "unverified", observed,
                                f"{c.attribute}={observed!r} is {'consistent' if ok else 'inconsistent'} but unverified ({entry.get('m')})")
    return ConstraintResult(c, "pass" if ok else "fail", observed)


def evaluate_budget(budget: Budget | None, price: Decimal | float | None, currency: str | None) -> Outcome | None:
    if budget is None:
        return None
    if price is None:
        return "unknown"
    if currency and currency.upper() != budget.currency:
        return "unknown"   # no FX conversion: a USD price neither passes nor fails an INR budget
    p = Decimal(str(price))
    if budget.max is not None and p > budget.max or budget.min is not None and p < budget.min:
        return "fail"
    return "pass"


def evaluate(constraints: list[Constraint], attrs: dict, *, budget: Budget | None = None,
             price: Any = None, currency: str | None = None) -> Evaluation:
    results = [evaluate_constraint(c, attrs) for c in constraints]
    b = evaluate_budget(budget, price, currency)
    hard = [r for r in results if r.constraint.hard and not r.constraint.needs_confirmation]
    if any(r.outcome == "fail" for r in hard) or (b == "fail" and budget is not None and budget.hard):
        status: Status = "excluded"
    elif all(r.outcome == "pass" for r in hard) and b in (None, "pass"):
        status = "match"
    else:
        status = "partial"
    return Evaluation(status, results, b)
