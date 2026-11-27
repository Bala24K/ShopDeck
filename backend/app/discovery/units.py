"""
Unit and currency normalisation.

One canonical unit per dimension; everything stored or compared is in it:

  data_size  GB      (1 TB = 1024 GB; MB -> GB)
  length     mm      (cm, m)
  period     months  (warranties: year = 12 months)
  count      (none)  dimensionless numbers such as shoe sizes
  display    inch    (screen diagonals are quoted in inches; kept as inches)
  frequency  Hz      (kHz/MHz/GHz scaled)
  mass       g       (kg, lb, oz)
  energy     Wh
  charge     mAh
  duration   h       (min -> h)
  power      W
  density    gsm     (fabric weight, g/m²)
  percent    %
  money      amount in the stated currency; only INR is recognised by
             symbol/word today, others need an explicit ISO code.

Parsing never guesses a unit: a bare number with no unit returns None from
`parse_quantity` unless the caller supplies `default_unit` from the
attribute's schema (e.g. RAM "16" in a spec table whose header says GB).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

# unit token -> (dimension, factor to canonical)
_UNITS: dict[str, tuple[str, float]] = {
    # data size -> GB
    "tb": ("data_size", 1024.0), "terabyte": ("data_size", 1024.0), "terabytes": ("data_size", 1024.0),
    "gb": ("data_size", 1.0), "gigabyte": ("data_size", 1.0), "gigabytes": ("data_size", 1.0),
    "mb": ("data_size", 1 / 1024), "megabyte": ("data_size", 1 / 1024), "megabytes": ("data_size", 1 / 1024),
    # length -> mm
    "mm": ("length", 1.0), "cm": ("length", 10.0), "m": ("length", 1000.0),
    "metre": ("length", 1000.0), "meter": ("length", 1000.0),
    # display diagonal -> inch
    "inch": ("display", 1.0), "inches": ("display", 1.0), '"': ("display", 1.0), "″": ("display", 1.0),
    # frequency -> Hz
    "hz": ("frequency", 1.0), "khz": ("frequency", 1e3), "mhz": ("frequency", 1e6), "ghz": ("frequency", 1e9),
    # mass -> g
    "g": ("mass", 1.0), "gm": ("mass", 1.0), "gms": ("mass", 1.0), "gram": ("mass", 1.0), "grams": ("mass", 1.0),
    "kg": ("mass", 1000.0), "kgs": ("mass", 1000.0), "kilogram": ("mass", 1000.0), "kilograms": ("mass", 1000.0),
    "lb": ("mass", 453.59237), "lbs": ("mass", 453.59237), "oz": ("mass", 28.349523125),
    # energy / charge / power
    "wh": ("energy", 1.0), "mah": ("charge", 1.0), "w": ("power", 1.0), "watt": ("power", 1.0), "watts": ("power", 1.0),
    # duration -> hours
    "h": ("duration", 1.0), "hr": ("duration", 1.0), "hrs": ("duration", 1.0), "hour": ("duration", 1.0), "hours": ("duration", 1.0),
    "min": ("duration", 1 / 60), "mins": ("duration", 1 / 60), "minutes": ("duration", 1 / 60),
    # warranty-style periods -> months
    "month": ("period", 1.0), "months": ("period", 1.0), "mo": ("period", 1.0),
    "year": ("period", 12.0), "years": ("period", 12.0), "yr": ("period", 12.0), "yrs": ("period", 12.0),
    # fabric weight
    "gsm": ("density", 1.0), "g/m2": ("density", 1.0), "g/m²": ("density", 1.0),
    # percent
    "%": ("percent", 1.0), "percent": ("percent", 1.0),
}

CANONICAL_UNIT = {
    "data_size": "GB", "length": "mm", "period": "months", "count": "", "display": "inch", "frequency": "Hz", "mass": "g",
    "energy": "Wh", "charge": "mAh", "power": "W", "duration": "h", "density": "gsm", "percent": "%",
}

_NUMBER = r"(\d+(?:[.,]\d+)*(?:\.\d+)?)"
_QUANTITY_RE = re.compile(_NUMBER + r"\s*-?\s*(" + "|".join(sorted((re.escape(u) for u in _UNITS), key=len, reverse=True)) + r")(?![a-z])", re.I)


@dataclass(frozen=True)
class Quantity:
    value: float          # in the canonical unit of `dimension`
    dimension: str
    unit: str             # canonical unit label
    raw: str              # the matched source text


def _to_float(token: str) -> float | None:
    # Indian/Western grouping: "1,00,000" / "100,000" -> 100000; "2.5" stays.
    cleaned = token.replace(",", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_quantity(text: str, *, dimension: str | None = None, default_unit: str | None = None) -> Quantity | None:
    """First quantity in `text` (optionally of a given dimension), converted
    to the canonical unit. A bare number only parses with `default_unit`."""
    if text is None:
        return None
    for m in _QUANTITY_RE.finditer(str(text)):
        unit = m.group(2).lower()
        dim, factor = _UNITS[unit]
        if dimension and dim != dimension:
            continue
        value = _to_float(m.group(1))
        if value is None:
            continue
        return Quantity(round(value * factor, 6), dim, CANONICAL_UNIT[dim], m.group(0))
    if default_unit:
        dim, factor = _UNITS[default_unit.lower()]
        if dimension and dim != dimension:
            return None
        bare = re.fullmatch(r"\s*" + _NUMBER + r"\s*", str(text))
        if bare and (value := _to_float(bare.group(1))) is not None:
            return Quantity(round(value * factor, 6), dim, CANONICAL_UNIT[dim], str(text).strip())
    return None


def find_quantities(text: str, dimension: str) -> list[Quantity]:
    out = []
    for m in _QUANTITY_RE.finditer(text or ""):
        unit = m.group(2).lower()
        dim, factor = _UNITS[unit]
        if dim == dimension and (v := _to_float(m.group(1))) is not None:
            out.append(Quantity(round(v * factor, 6), dim, CANONICAL_UNIT[dim], m.group(0)))
    return out


# ---------------------------------------------------------------- money

@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str
    raw: str


_INR_PREFIX = r"(?:₹|rs\.?|inr)\s*"
_INR_SUFFIX = r"\s*(?:rupees|rupee|rs\.?|inr|/-)"
_AMOUNT = r"(\d+(?:,\d+)*(?:\.\d+)?)\s*(k|thousand|lakh|lakhs|lac)?"
_MONEY_PREFIX_RE = re.compile(_INR_PREFIX + _AMOUNT, re.I)
_MONEY_SUFFIX_RE = re.compile(_AMOUNT + _INR_SUFFIX, re.I)
_MULTIPLIER = {"k": 1_000, "thousand": 1_000, "lakh": 100_000, "lakhs": 100_000, "lac": 100_000}


def _amount(number: str, mult: str | None) -> Decimal | None:
    try:
        value = Decimal(number.replace(",", ""))
    except InvalidOperation:
        return None
    return value * _MULTIPLIER.get((mult or "").lower(), 1)


def find_money(text: str) -> list[tuple[Money, int, int]]:
    """INR amounts with their span: '₹1,500', 'Rs. 70k', '90000 rupees', '1.2 lakh rs'."""
    found: list[tuple[Money, int, int]] = []
    taken: list[tuple[int, int]] = []
    for regex in (_MONEY_PREFIX_RE, _MONEY_SUFFIX_RE):
        for m in regex.finditer(text or ""):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            amt = _amount(m.group(1), m.group(2))
            if amt is not None:
                found.append((Money(amt, "INR", m.group(0)), m.start(), m.end()))
                taken.append((m.start(), m.end()))
    return sorted(found, key=lambda t: t[1])


def parse_price(value, currency: str | None = None) -> Money | None:
    """Price as delivered by a source: a number (with a separate currency
    field) or a string like '₹1,299.00'. Returns None rather than guessing a
    currency for a bare number with no currency given."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float, Decimal)):
        return Money(Decimal(str(value)), currency.upper(), str(value)) if currency else None
    text = str(value)
    hits = find_money(text)
    if hits:
        return hits[0][0]
    m = re.search(r"\d+(?:,\d+)*(?:\.\d+)?", text)
    if m and currency:
        amt = _amount(m.group(0), None)
        return Money(amt, currency.upper(), text) if amt is not None else None
    return None
