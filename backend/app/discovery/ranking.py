"""
Category-aware ranking with explanations.

Order of operations for each candidate listing:
  1. hard constraints + budget -> match / partial / excluded (query/evaluate)
     Excluded listings are never ranked; they're counted with the reason.
  2. components, each in [0, 1] or None when there is nothing to measure:
       relevance     RRF of lexical (tsvector + trigram) and semantic (pgvector)
                     ranks over the candidate set, computed in SQL
       preferences   weighted satisfaction of soft constraints (use cases,
                     "preferably ..."): pass 1, unverified-consistent 0.5,
                     unknown 0, contradicted -0.5 (floored at 0 overall)
       evidence      quality wishes ("durable", "good battery") scored ONLY
                     from evidence: review themes (positive vs negative
                     mentions, with sample size) and the quality's attribute
                     signals. No evidence -> None, reported as such
       value         price vs the median of comparable results in the same
                     currency (cheaper than median -> > 0.5)
       freshness     1.0 when checked within the fresh window, decaying to 0
                     at the stale window
  3. score = Σ weight_c * component_c over components that exist, divided by
     the weights that exist (so missing evidence doesn't silently count as
     zero), minus missing_penalty * (share of hard/preferred attributes
     unknown). Weights come from the category's RankingProfile.
  4. explanation: every component's value and contribution, plus drawbacks
     (unknown hard requirements, contradicted preferences, negative review
     themes, above-median price, stale price).

No quality, durability or reliability number is ever produced without
evidence; "reliable laptop" with no reviews ranks on the other components
and says "no reliability evidence".
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text

from app.discovery.categories import RankingProfile, get_registry
from app.discovery.query.evaluate import Evaluation, evaluate, satisfies
from app.discovery.query.schema import StructuredQuery

SORTS = ("best", "price_asc", "price_desc", "spec_match", "newest", "availability")


@dataclass
class QualityEvidence:
    """Per listing, per quality wish (filled by reviews.evidence_for())."""
    score: float | None          # 0..1, None = no evidence
    positive: int = 0
    negative: int = 0
    sample: int = 0              # reviews considered
    themes: dict = field(default_factory=dict)   # theme -> {"positive": n, "negative": n, "quotes": [...]}


@dataclass
class Ranked:
    listing: object
    evaluation: Evaluation
    score: float
    components: dict[str, float | None]
    explanation: list[dict]
    drawbacks: list[str]
    evidence: dict[str, QualityEvidence]

    def to_dict(self) -> dict:
        return {
            "status": self.evaluation.status, "score": round(self.score, 4),
            "components": {k: (round(v, 4) if v is not None else None) for k, v in self.components.items()},
            "constraints": [r.to_dict() for r in self.evaluation.results],
            "budget": self.evaluation.budget, "missing": self.evaluation.missing,
            "explanation": self.explanation, "drawbacks": self.drawbacks,
            "evidence": {k: {"score": e.score, "positive": e.positive, "negative": e.negative, "sample": e.sample,
                             "themes": e.themes} for k, e in self.evidence.items()},
        }


def relevance_scores(db, ids: list[UUID], query: str) -> dict[UUID, float]:
    """RRF over lexical and semantic ranks restricted to the candidates."""
    if not ids or not query.strip():
        return {}
    from app.search.semantic import EMBEDDING_MODEL, embed_text

    vec = "[" + ",".join(f"{x:.6f}" for x in embed_text(query)) + "]"
    rows = db.execute(text("""
        WITH c AS (
          SELECT id,
                 ts_rank_cd(search_tsv, plainto_tsquery('english', :q)) + similarity(title, :q) AS lex,
                 CASE WHEN embedding IS NOT NULL AND embedding_model = :model
                      THEN 1 - (embedding <=> CAST(:vec AS vector)) END AS sem
          FROM listings WHERE id = ANY(:ids)
        )
        SELECT id, lex, sem,
               rank() OVER (ORDER BY lex DESC) AS r_lex,
               rank() OVER (ORDER BY sem DESC NULLS LAST) AS r_sem
        FROM c
    """), {"q": query, "ids": ids, "vec": vec, "model": EMBEDDING_MODEL}).all()
    k = 60
    raw = {r.id: 1 / (k + r.r_lex) + (1 / (k + r.r_sem) if r.sem is not None else 0) for r in rows}
    top = max(raw.values(), default=0) or 1
    return {i: v / top for i, v in raw.items()}


def _preference_score(ev: Evaluation) -> float | None:
    prefs = [r for r in ev.results if not r.constraint.hard or r.constraint.needs_confirmation]
    if not prefs:
        return None
    total = sum(r.constraint.weight for r in prefs) or 1.0
    got = sum(r.constraint.weight * {"pass": 1.0, "unverified": 0.5, "unknown": 0.0, "fail": -0.5}[r.outcome] for r in prefs)
    return max(0.0, got / total)


def _quality_score(listing, sq: StructuredQuery, spec, evidence: dict[str, QualityEvidence]) -> tuple[float | None, list[dict]]:
    if not sq.qualities or spec is None:
        return None, []
    parts, notes = [], []
    for wish in sq.qualities:
        quality = next((q for q in spec.qualities if q.key == wish.key), None)
        if quality is None:
            continue
        ev = evidence.get(wish.key)
        review_score = ev.score if ev and ev.score is not None else None
        signals = []
        for p in quality.attribute_signals:
            entry = (listing.attrs or {}).get(p.attribute)
            if entry and entry.get("verified") and entry.get("v") is not None:
                signals.append((p.weight, 1.0 if satisfies({"true": "is_true"}.get(p.op, p.op), p.value, entry["v"]) else 0.0))
        signal_score = sum(w * s for w, s in signals) / sum(w for w, _ in signals) if signals else None
        if review_score is None and signal_score is None:
            notes.append({"quality": wish.key, "text": wish.text, "score": None, "detail": f"no {wish.key.replace('_', ' ')} evidence"})
            continue
        # Reviews (when there are enough) outweigh spec signals for subjective qualities.
        if review_score is not None and signal_score is not None:
            w = min(1.0, (ev.sample or 0) / 20)
            score = w * review_score + (1 - w) * signal_score
        else:
            score = review_score if review_score is not None else signal_score
        parts.append(score)
        notes.append({"quality": wish.key, "text": wish.text, "score": round(score, 3),
                      "reviews": ev.sample if ev else 0, "signals": len(signals)})
    return (sum(parts) / len(parts) if parts else None), notes


def _freshness(listing, now: datetime, fresh_s: int, stale_s: int) -> float | None:
    checked = listing.last_checked_at or listing.last_fetched_at
    if checked is None:
        return None
    age = (now - checked).total_seconds()
    if age <= fresh_s:
        return 1.0
    if age >= stale_s:
        return 0.0
    return 1.0 - (age - fresh_s) / max(1.0, stale_s - fresh_s)


def rank(listings: list, sq: StructuredQuery, *, relevance: dict[UUID, float] | None = None,
         evidence: dict[UUID, dict[str, QualityEvidence]] | None = None, now: datetime | None = None,
         fresh_seconds: int = 900, stale_seconds: int = 86_400, sort: str = "best",
         preferred_retailers: list[str] | None = None) -> tuple[list[Ranked], dict[str, int]]:
    """Returns (ranked non-excluded listings, {exclusion reason: count})."""
    registry = get_registry()
    now = now or datetime.utcnow()
    relevance = relevance or {}
    evidence = evidence or {}
    spec = registry.maybe(sq.category)
    profile: RankingProfile = (spec.ranking if spec else None) or RankingProfile()
    considered_attrs = {c.attribute for c in sq.constraints}

    evaluated = []
    excluded: dict[str, int] = {}
    for l in listings:
        if sq.category and l.category_key and spec and not (
                l.category_key == sq.category or l.category_key.startswith(sq.category + ".")):
            excluded["different category"] = excluded.get("different category", 0) + 1
            continue
        ev = evaluate(sq.constraints, l.attrs or {}, budget=sq.budget, price=l.price_min, currency=l.currency)
        if ev.status == "excluded":
            reason = ", ".join(ev.failed) or ("over budget" if ev.budget == "fail" else "excluded")
            excluded[reason] = excluded.get(reason, 0) + 1
            continue
        evaluated.append((l, ev))

    prices = [Decimal(str(l.price_min)) for l, _ in evaluated
              if l.price_min is not None and (l.currency or "INR") == (sq.budget.currency if sq.budget else "INR")]
    median = statistics.median(prices) if len(prices) >= 3 else None

    ranked: list[Ranked] = []
    for l, ev in evaluated:
        ev_for = evidence.get(l.id, {})
        quality, quality_notes = _quality_score(l, sq, spec, ev_for)
        value = None
        if median and l.price_min is not None:
            ratio = float((median - Decimal(str(l.price_min))) / median)
            value = max(0.0, min(1.0, 0.5 + ratio))
        components = {
            "relevance": relevance.get(l.id),
            "preferences": _preference_score(ev),
            "evidence": quality,
            "value": value,
            "freshness": _freshness(l, now, fresh_seconds, stale_seconds),
        }
        weights = {"relevance": profile.relevance, "preferences": profile.preferences, "evidence": profile.evidence,
                   "value": profile.value, "freshness": profile.freshness}
        present = {k: v for k, v in components.items() if v is not None}
        wsum = sum(weights[k] for k in present) or 1.0
        base = sum(weights[k] * v for k, v in present.items()) / wsum
        unknown = [a for a in considered_attrs if not ((l.attrs or {}).get(a) or {}).get("verified")]
        missing_share = len(unknown) / len(considered_attrs) if considered_attrs else 0.0
        score = base - profile.missing_penalty * missing_share

        explanation = [{"factor": k, "value": (round(v, 3) if v is not None else None), "weight": weights[k],
                        "contribution": round(weights[k] * v / wsum, 4) if v is not None else None} for k, v in components.items()]
        if missing_share:
            explanation.append({"factor": "missing_data", "value": round(missing_share, 3), "weight": -profile.missing_penalty,
                                "contribution": round(-profile.missing_penalty * missing_share, 4), "attributes": sorted(unknown)})
        explanation.extend({"factor": "quality", **n} for n in quality_notes)

        drawbacks = []
        for r in ev.results:
            label = _label(spec, r.constraint.attribute)
            if r.constraint.hard and r.outcome == "unknown":
                drawbacks.append(f"{label} not stated")
            elif r.constraint.hard and r.outcome == "unverified":
                drawbacks.append(f"{label} not verified ({r.detail})")
            elif not r.constraint.hard and r.outcome == "fail":
                drawbacks.append(f"{label} doesn't match your preference")
        if ev.budget == "unknown" and sq.budget:
            drawbacks.append("price unknown or in another currency")
        for q, e in ev_for.items():
            for theme, counts in (e.themes or {}).items():
                if counts.get("negative", 0) and counts.get("negative", 0) >= max(2, counts.get("positive", 0)):
                    drawbacks.append(f"{counts['negative']} of {e.sample} reviews mention {theme.replace('_', ' ')} problems")
        for n in quality_notes:
            if n["score"] is None:
                drawbacks.append(n["detail"])
        if value is not None and value < 0.4:
            drawbacks.append("priced above the median of comparable results")
        if components["freshness"] == 0.0:
            drawbacks.append("price and availability may be out of date")
        ranked.append(Ranked(l, ev, score, components, explanation, drawbacks, ev_for))

    ranked.sort(key=_sort_key(sort, preferred_retailers))
    return ranked, excluded


def _label(spec, key: str) -> str:
    if spec:
        a = next((a for a in spec.attributes if a.key == key), None)
        if a:
            return a.label
    return key.replace("_", " ")


def _sort_key(sort: str, preferred: list[str] | None):
    status_order = {"match": 0, "partial": 1}
    pref = {k: i for i, k in enumerate(preferred or [])}

    def key(r: Ranked):
        l = r.listing
        status = status_order[r.evaluation.status]
        price = float(l.price_min) if l.price_min is not None else float("inf")
        retailer_rank = pref.get(getattr(getattr(l, "retailer", None), "key", None), len(pref))
        if sort == "price_asc":
            return (status, price, -r.score)
        if sort == "price_desc":
            return (status, -price if price != float("inf") else float("inf"), -r.score)
        if sort == "spec_match":
            return (status, -(r.components["preferences"] or 0), len(r.evaluation.missing), -r.score)
        if sort == "newest":
            return (status, -(l.first_seen_at.timestamp() if l.first_seen_at else 0), -r.score)
        if sort == "availability":
            return (status, 0 if l.availability == "in_stock" else 1, -r.score)
        return (status, retailer_rank if pref else 0, -r.score, str(l.id))
    return key
