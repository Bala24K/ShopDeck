"""
Deterministic query interpreter. No network, no model: the same text always
yields the same StructuredQuery, so basic search never depends on an LLM.

Steps
  1. category    longest synonym match over leaf categories (whole words),
                 minus `exclude` phrases ("laptop bag" is not a laptop). A
                 parent-only match ("shoes") searches the parent category and
                 lists its leaves as alternatives instead of guessing one.
  2. budget      INR amounts with a comparator ("under ₹1,500", "70k-90k",
                 "between 4000 and 5000 rupees"). A bare number after a budget
                 word ("under 70000") is read as INR and flagged as assumed.
  3. attributes  every schema attribute that can filter or rank:
                   NUMBER    quantities of its dimension; when several
                             attributes share a dimension (RAM vs storage) the
                             nearest alias decides ("16GB RAM"), then the
                             value's plausibility bounds ("1TB" can only be
                             storage), else it's reported as ambiguous
                   ENUM      value phrases; two values joined by "or" => `in`,
                             otherwise ambiguity
                   BOOLEAN   alias phrases, negated by "no"/"without"
                   COMPOSITION  "100% cotton"
  4. use cases   category phrases ("daily road running") -> preferences
  5. qualities   "durable", "reliable", "comfortable" -> evidence wishes
  6. keywords    words describing the product + unrecognised words (brands,
                 model names), in the user's order: what retailers are sent.

Hard vs soft: constraints from the user's words are hard unless their clause
carries a soft marker ("preferably", "ideally", "if possible", ...).
Use-case and quality-derived items are always preferences.
"""
from __future__ import annotations

import re
from decimal import Decimal

from app.discovery import units
from app.discovery.attributes import InvalidValue, find_values, normalize, parse_composition
from app.discovery.categories import AttrType, CategorySpec, Method, get_registry
from app.discovery.query.schema import Ambiguity, Budget, Constraint, QualityWish, StructuredQuery

SOFT_MARKERS = ("preferably", "ideally", "if possible", "nice to have", "would like", "prefer", "bonus if", "optionally")
_SOFT_WORDS = {w for m in SOFT_MARKERS for w in m.split()}
MIN_WORDS = ("above", "over", "more than", "at least", "minimum", "min", "starting")
COMPARATOR_WORDS = {"at", "least", "most", "than", "more", "less", "higher", "lower", "above", "over", "minimum",
                    "maximum", "min", "max", "upto", "up"}
FILLER = {
    "find", "me", "a", "an", "the", "some", "for", "with", "and", "or", "of", "in", "on", "to", "i", "want", "need",
    "looking", "look", "search", "show", "get", "buy", "good", "best", "suitable", "that", "is", "are", "has", "have",
    "under", "below", "rs", "inr", "rupees", "please", "which", "very", "really", "quality", "great", "nice", "within",
}
WORD = re.compile(r"[a-z0-9][a-z0-9\-\.%/+]*", re.I)
NUMERIC = re.compile(r"[\d,₹.]+k?")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower().replace("’", "'")).strip()


def _find(phrase: str, text: str):
    return re.finditer(r"(?<![a-z0-9])" + re.escape(phrase.lower()) + r"(?![a-z0-9])", text)


def _clause(text: str, start: int, end: int) -> str:
    """The comma/semicolon/'and'/'but'-delimited clause containing [start, end)."""
    seps = (",", ";", " and ", " but ")
    left = max(text.rfind(sep, 0, start) for sep in seps)
    rights = [i for sep in seps if (i := text.find(sep, end)) != -1]
    return text[left + 1 if left >= 0 else 0: min(rights) if rights else len(text)]


def _is_soft(text: str, start: int, end: int) -> bool:
    clause = _clause(text, start, end)
    return any(re.search(r"(?<![a-z])" + re.escape(m) + r"(?![a-z])", clause) for m in SOFT_MARKERS)


class Span:
    """Character spans consumed by recognised items, with what consumed them.
    Kinds describing the product ("category", "attr", "ambiguous") feed the
    retailer keywords; "budget", "quality", "use_case", "meta" don't."""

    KEYWORD_KINDS = {"category", "attr", "ambiguous"}

    def __init__(self) -> None:
        self.spans: list[tuple[int, int, str]] = []

    def add(self, s: int, e: int, kind: str = "meta") -> None:
        self.spans.append((s, e, kind))

    def overlaps(self, s: int, e: int) -> bool:
        return any(s < b and a < e for a, b, _ in self.spans)

    def kind_at(self, s: int, e: int) -> str | None:
        return next((k for a, b, k in self.spans if s < b and a < e), None)


# ------------------------------------------------------------------ category

def detect_category(text: str, registry=None) -> tuple[CategorySpec | None, float, list[str], tuple[int, int] | None]:
    registry = registry or get_registry()
    scores: list[tuple[int, str, tuple[int, int]]] = []
    for cat in registry.leaves():
        excluded = [m.span() for ph in cat.exclude for m in _find(ph, text)]
        best = None
        for ph in cat.synonyms:
            for m in _find(ph, text):
                if any(m.start() < e and s < m.end() for s, e in excluded):
                    continue
                if best is None or len(ph) > best[0]:
                    best = (len(ph), m.span())
        if best:
            scores.append((best[0], cat.key, best[1]))
    if scores:
        scores.sort(key=lambda t: -t[0])
        top = scores[0][0]
        tied = [k for n, k, _ in scores if n == top]
        if len(tied) == 1:
            others = [k for _, k, _ in scores[1:]]
            return registry.get(scores[0][1]), (0.9 if not others else 0.7), others, scores[0][2]
        return None, 0.0, tied, None
    for cat in registry.all():
        if not cat.abstract:
            continue
        m = next((m for ph in sorted(cat.synonyms, key=len, reverse=True) for m in _find(ph, text)), None)
        if m and not any(m.start() < e and s < m.end() for c in registry.leaves() for ph in c.exclude for s, e in (x.span() for x in _find(ph, text))):
            leaves = [c.key for c in registry.leaves() if c.key.startswith(cat.key + ".")]
            return cat, 0.5, leaves, m.span()
    return None, 0.0, [], None


# ------------------------------------------------------------------ budget

_UNIT_AHEAD = "|".join(sorted((re.escape(u) for u in units._UNITS), key=len, reverse=True))
_BARE_AFTER = re.compile(r"(?<![a-z])(under|below|less than|within|upto|up to|budget(?: of| is)?|max(?:imum)?|above|over|more than|at least)\s+(\d{3,}(?:,\d+)*(?:\.\d+)?)(?!\s*-?\s*(?:" + _UNIT_AHEAD + r")(?![a-z]))\s*(k|lakh|lakhs)?(?![\w%])")
_RANGE = re.compile(r"(?:between\s+)?(₹|rs\.?\s*|inr\s*)?(\d+(?:,\d+)*)\s*(k)?\s*(?:-|–|to|and)\s*(₹|rs\.?\s*|inr\s*)?(\d+(?:,\d+)*)\s*(k)?(\s*(?:rupees|rs|inr))?")


def parse_budget(text: str, spans: Span) -> tuple[Budget | None, list[Ambiguity]]:
    amb: list[Ambiguity] = []
    lo = hi = None
    raw: list[str] = []
    assumed = False

    for m in _RANGE.finditer(text):
        has_currency = bool(m.group(1) or m.group(4) or m.group(7))
        if not has_currency and not re.search(r"between|budget|price", text[max(0, m.start() - 12): m.start() + 8]):
            continue
        a = Decimal(m.group(2).replace(",", "")) * (1000 if m.group(3) else 1)
        b = Decimal(m.group(5).replace(",", "")) * (1000 if m.group(6) else 1)
        if a >= 100 and b > a:
            lo, hi, assumed = a, b, not has_currency
            spans.add(*m.span(), "budget")
            raw.append(m.group(0).strip())
            break

    if hi is None:
        found = units.find_money(text)
        for money, s, e in found:
            before = text[max(0, s - 18): s]
            if any(re.search(r"(?<![a-z])" + re.escape(w) + r"\s*$", before) for w in MIN_WORDS):
                lo = money.amount
            else:  # "under ₹1,500" or a bare "₹1,500" both read as a ceiling
                hi = money.amount if hi is None else min(hi, money.amount)
            spans.add(s, e, "budget")
            raw.append(text[s:e].strip())
        if not found:
            for m in _BARE_AFTER.finditer(text):
                amount = Decimal(m.group(2).replace(",", "")) * {"k": 1000, "lakh": 100000, "lakhs": 100000}.get(m.group(3) or "", 1)
                if m.group(1) in ("above", "over", "more than", "at least"):
                    lo = amount
                else:
                    hi = amount
                spans.add(*m.span(), "budget")
                raw.append(m.group(0).strip())
                assumed = True
    if lo is None and hi is None:
        return None, amb
    if assumed:
        amb.append(Ambiguity(text=", ".join(raw), reason="no currency given; read as INR (region default)", candidates=["INR"]))
    return Budget(min=lo, max=hi, currency="INR", text=", ".join(raw), currency_assumed=assumed), amb


# ------------------------------------------------------------------ attributes

def _comparator(text: str, s: int, e: int, higher_is_better: bool | None) -> str:
    before, after = text[max(0, s - 16): s], text[e: e + 14]
    if any(re.search(re.escape(w) + r"\s*$", before) for w in ("at least", "minimum", "min", "over", "above", "more than")) or \
            any(re.match(r"\s*" + re.escape(w), after) for w in ("+", "or more", "or higher", "or above", "and above")):
        return "gte"
    if any(re.search(re.escape(w) + r"\s*$", before) for w in ("under", "below", "at most", "less than", "max", "maximum", "within", "lighter than")) or \
            any(re.match(r"\s*" + re.escape(w), after) for w in ("or less", "or lower", "max")):
        return "lte"
    if higher_is_better is True:
        return "gte"
    if higher_is_better is False:
        return "lte"
    return "eq"


def _alias_distance(text: str, s: int, e: int, aliases: tuple[str, ...], window: int = 18):
    """(distance in chars, alias span) of the closest alias within `window`
    of [s, e). Crossing a comma/semicolon adds a clause-break penalty, so in
    "16GB RAM, 1TB SSD" the RAM alias belongs to 16GB, not 1TB."""
    best = None
    lo = max(0, s - window)
    for a in aliases:
        for m in _find(a, text[lo: e + window]):
            a0, a1 = m.start() + lo, m.end() + lo
            if a0 < e and s < a1:
                continue
            gap = text[e:a0] if a0 >= e else text[a1:s]
            # An alias after the number ("512GB SSD") beats one before it at the
            # same distance ("DDR5 512GB"): units precede the noun they describe.
            d = (a0 - e if a0 >= e else s - a1 + 0.5) + (25 if ("," in gap or ";" in gap) else 0)
            if best is None or d < best[0]:
                best = (d, (a0, a1))
    return best


def parse_attributes(text: str, cat: CategorySpec, spans: Span) -> tuple[list[Constraint], list[Ambiguity]]:
    constraints: list[Constraint] = []
    amb: list[Ambiguity] = []
    attrs = [a for a in cat.attributes if a.hard_filterable or a.ranking]

    # composition first: "100% cotton" must not also become a material mention
    for a in attrs:
        if a.type is AttrType.COMPOSITION:
            for m in re.finditer(r"\d{1,3}\s*%\s*(?:[a-z\-]+\s+){0,2}[a-z]+(?:\s*(?:,|and|/)\s*\d{1,3}\s*%\s*(?:[a-z\-]+\s+){0,2}[a-z]+)*", text):
                comp = parse_composition(m.group(0))
                if comp:
                    # end the span at the last fibre word, so "100% cotton oversized tee"
                    # leaves "oversized" for the fit attribute
                    from app.discovery.attributes import FIBRE_SYNONYMS
                    ends = [m.start() + f.end() for ph in (p for ps in FIBRE_SYNONYMS.values() for p in ps)
                            for f in _find(ph, m.group(0))]
                    span = (m.start(), max(ends) if ends else m.end())
                    constraints.append(Constraint(attribute=a.key, op="composition_min", value=comp, unit="%",
                                                  hard=not _is_soft(text, *span), text=text[span[0]:span[1]]))
                    spans.add(*span, "attr")

    by_dim: dict[str, list] = {}
    for a in attrs:
        if a.type is AttrType.NUMBER and a.dimension != "count":
            by_dim.setdefault(a.dimension, []).append(a)
    for dim, candidates in by_dim.items():
        for q in units.find_quantities(text, dim):
            s = text.find(q.raw.lower())
            while s != -1 and spans.overlaps(s, s + len(q.raw)):
                s = text.find(q.raw.lower(), s + 1)
            if s == -1:
                continue
            e = s + len(q.raw)
            dists = {a.key: _alias_distance(text, s, e, a.aliases + (a.label.lower(),)) for a in candidates}
            ranked = sorted((d[0], a.key) for a in candidates if (d := dists[a.key]) is not None)
            if ranked:
                nearest = [k for d, k in ranked if d == ranked[0][0]]
                named = [a for a in candidates if a.key in nearest]
            else:
                named = []
            plausible = []
            for a in (named or candidates):
                try:
                    plausible.append((a, normalize(a, q.raw, method=Method.USER)))
                except InvalidValue:
                    pass
            if len(plausible) != 1:
                if plausible or named:
                    amb.append(Ambiguity(text=q.raw, reason=f"which {dim.replace('_', ' ')} attribute?",
                                         candidates=[a.key for a, _ in plausible] or [a.key for a in named]))
                    spans.add(s, e, "ambiguous")
                continue
            a, nv = plausible[0]
            constraints.append(Constraint(attribute=a.key, op=_comparator(text, s, e, a.higher_is_better), value=nv.value,
                                          unit=nv.unit, hard=not _is_soft(text, s, e), text=q.raw))
            spans.add(s, e, "attr")
            if dists.get(a.key):
                spans.add(*dists[a.key][1], "attr")   # the alias that decided it ("RAM")

    for a in attrs:
        if a.type in (AttrType.ENUM, AttrType.MULTI_ENUM):
            hits = [(v, s, e) for v, s, e in find_values(text, a) if not spans.overlaps(s, e)]
            if not hits:
                continue
            values = sorted({v for v, _, _ in hits})
            s0, e0 = hits[0][1], hits[-1][2]
            soft = all(_is_soft(text, s, e) for _, s, e in hits)
            for _, s, e in hits:
                spans.add(s, e, "attr")
                d = _alias_distance(text, s, e, a.aliases, window=8)
                if d and not spans.overlaps(*d[1]):
                    spans.add(*d[1], "attr")       # "IPS panel": the alias is part of the phrase
            if a.type is AttrType.MULTI_ENUM:
                for v in values:
                    constraints.append(Constraint(attribute=a.key, op="contains", value=v, hard=not soft, text=text[s0:e0]))
            elif len(values) == 1:
                constraints.append(Constraint(attribute=a.key, op="eq", value=values[0], hard=not soft, text=text[s0:e0]))
            elif re.search(r"\bor\b|/", text[s0:e0]):
                constraints.append(Constraint(attribute=a.key, op="in", value=values, hard=not soft, text=text[s0:e0]))
            else:
                amb.append(Ambiguity(text=text[s0:e0], reason=f"several {a.label.lower()} values named", candidates=values))
        elif a.type is AttrType.BOOLEAN:
            for alias in sorted(a.aliases + (a.label.lower(),), key=len, reverse=True):
                m = next(_find(alias, text), None)
                if m and not spans.overlaps(*m.span()):
                    negated = re.search(r"(?<![a-z])(no|without|not|non)\s*-?\s*$", text[max(0, m.start() - 10): m.start()])
                    constraints.append(Constraint(attribute=a.key, op="is_false" if negated else "is_true",
                                                  hard=not _is_soft(text, *m.span()), text=m.group(0)))
                    spans.add(*m.span(), "attr")
                    break
    return constraints, amb


# ------------------------------------------------------------------ main

def interpret(query: str, *, registry=None, category: str | None = None) -> StructuredQuery:
    """Interpret `query`. Passing `category` (a user's explicit choice)
    skips detection."""
    registry = registry or get_registry()
    sq = StructuredQuery(original=query)  # validates emptiness/length
    text = _norm(sq.original)
    spans = Span()

    sq.budget, sq.ambiguities = parse_budget(text, spans)

    if category:
        cat, conf, alts, cspan = registry.get(category), 1.0, [], None
        for ph in sorted(cat.synonyms, key=len, reverse=True):
            if (m := next(_find(ph, text), None)):
                cspan = m.span()
                break
    else:
        cat, conf, alts, cspan = detect_category(text, registry)
    sq.category_alternatives = alts
    if cspan:
        spans.add(*cspan, "category")
    if cat is None:
        sq.ambiguities.append(Ambiguity(text=sq.original, reason="several categories match" if alts else "category not recognised",
                                        candidates=alts))
        sq.region, sq.merchants = _region(text, spans)
        sq.keywords = _keywords(text, spans, None)
        sq.unparsed = _unparsed(text, spans)
        return sq
    sq.category, sq.category_confidence, sq.schema_version = cat.key, conf, cat.version

    constraints, amb = parse_attributes(text, cat, spans)
    sq.constraints.extend(constraints)
    sq.ambiguities.extend(amb)

    for uc in cat.use_cases:
        for ph in sorted(uc.phrases, key=len, reverse=True):
            m = next(_find(ph, text), None)
            if not m:
                continue
            sq.use_cases.append(uc.key)
            for w in WORD.finditer(text, m.start(), m.end()):   # words not already claimed (e.g. by the category)
                if not spans.overlaps(*w.span()):
                    spans.add(*w.span(), "use_case")
            for p in uc.preferences:
                if not any(c.attribute == p.attribute and c.source == "query" for c in sq.constraints):
                    sq.constraints.append(Constraint(attribute=p.attribute, op={"true": "is_true"}.get(p.op, p.op), value=p.value,
                                                     hard=False, weight=p.weight, source="use_case", text=m.group(0)))
            break

    for q in cat.qualities:
        for ph in sorted(q.phrases, key=len, reverse=True):
            m = next(_find(ph, text), None)
            if m and not spans.overlaps(*m.span()):
                sq.qualities.append(QualityWish(key=q.key, text=m.group(0)))
                spans.add(*m.span(), "quality")
                break

    sq.region, sq.merchants = _region(text, spans)
    sq.keywords = _keywords(text, spans, cat)
    sq.unparsed = _unparsed(text, spans)
    return sq


def _region(text: str, spans: Span) -> tuple[str | None, list[str]]:
    for m in re.finditer(r"(?:ships?|shipping|delivery|deliver(?:ed)?)\s+(?:to|in)\s+india|\bin india\b|\bindian\b", text):
        spans.add(*m.span(), "meta")
    merchants = []
    for m in re.finditer(r"(?<![a-z])(?:on|from|at)\s+(amazon|flipkart|myntra|ajio|croma|reliance digital|tata cliq)(?![a-z])", text):
        merchants.append(m.group(1))
        spans.add(*m.span(), "meta")
    return "IN", merchants


def _skippable(w: str) -> bool:
    return w in FILLER or w in COMPARATOR_WORDS or w in _SOFT_WORDS or bool(NUMERIC.fullmatch(w))


def _keywords(text: str, spans: Span, cat: CategorySpec | None) -> str:
    """Retailer keyword query in the user's word order: words describing the
    product (category phrase, recognised attribute words, ambiguous
    quantities) plus unrecognised words, which may be brands or model names.
    Budget, quality, use-case, comparator and filler words are dropped: a
    retailer can't search for "durable", and titles don't say it."""
    words = []
    for m in WORD.finditer(text):
        w = m.group(0).strip(".,")
        kind = spans.kind_at(*m.span())
        if (kind is not None and kind not in Span.KEYWORD_KINDS) or (kind is None and _skippable(w)):
            continue
        words.append(w)
    kw = " ".join(dict.fromkeys(words))
    if cat and cat.search_terms and not any(next(_find(t, kw), None) for t in (*cat.synonyms, *cat.search_terms)):
        kw = (kw + " " + cat.search_terms[0]).strip()
    return kw[:200]


def _unparsed(text: str, spans: Span) -> list[str]:
    return [w for m in WORD.finditer(text)
            if not spans.overlaps(*m.span()) and not _skippable(w := m.group(0).strip(".,"))]
