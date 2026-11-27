"""
Review ingestion and evidence-backed themes.

Sources: only where permitted. Today that is schema.org Review markup a
store publishes in its product pages (Shopify connector, get_reviews) and
any connector that declares `reviews`. Marketplace reviews (Amazon,
Flipkart) are not available through the integrations implemented here.

ingest_reviews()
  * upsert by (listing, source_review_id); author handles are stored only
    as sha256 hashes
  * flags, which exclude a review from evidence counts:
      duplicate_text           same normalised text already on this listing
      cross_product_duplicate  same text on a listing of a different product
      burst                    part of an unusual cluster (>= 5 reviews in 24 h
                               making up most of a listing's reviews)
extract_themes()
  * category review themes (positive/negative phrase lexicons), whole-word,
    with negation handling ("not comfortable" -> negative comfort)
  * every mention is stored as review_evidence with the exact sentence as
    `quote` and its character offsets; validate_quote() rejects any quote
    that is not a substring at those offsets, so no summary can cite text
    the review doesn't contain (the hook an LLM summariser would have to
    pass; none is enabled)
evidence_for()
  * per listing and quality wish: positive/negative mention counts per
    theme over unflagged reviews, pooled across listings of the same
    canonical product; score = (pos + 1) / (pos + neg + 2) only when there
    is at least one mention, else no evidence. Sample sizes and up to three
    quotes per theme are returned with source links.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.discovery.categories import get_registry
from app.discovery.connectors.base import RawReview
from app.discovery.persistence import utcnow
from app.discovery.query.schema import StructuredQuery
from app.discovery.ranking import QualityEvidence
from app.models.discovery import Listing, Review, ReviewEvidence

NEGATIONS = ("not", "no", "never", "isn't", "wasn't", "doesn't", "didn't", "don't", "hardly", "barely", "without")
BURST_MIN = 5
SENTENCE = re.compile(r"[^.!?\n]+[.!?]?")


def normalise_text(body: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", re.sub(r"\s+", " ", body.lower())).strip()


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def ingest_reviews(db: Session, listing: Listing, raws: list[RawReview], now: datetime | None = None) -> list[UUID]:
    now = now or utcnow()
    ids = []
    for r in raws:
        body = (r.body or "").strip()
        if not body or not r.source_review_id:
            continue
        rating = r.rating if r.rating is None or 0 <= r.rating <= 5 else None
        values = dict(rating=rating, title=(r.title or None) and r.title[:500], body=body[:10000],
                      author_hash=_sha(r.author.strip().lower()) if r.author else None, verified_purchase=r.verified_purchase,
                      reviewed_at=r.reviewed_at, url=r.url, text_hash=_sha(normalise_text(body)), fetched_at=now)
        stmt = pg_insert(Review).values(id=uuid4(), listing_id=listing.id, source_review_id=str(r.source_review_id)[:255], flags=[], **values)
        rid = db.execute(stmt.on_conflict_do_update(constraint="uq_review_listing_source", set_=values).returning(Review.id)).scalar_one()
        ids.append(rid)
    db.flush()
    flag_reviews(db, listing)
    return ids


def flag_reviews(db: Session, listing: Listing) -> None:
    reviews = db.execute(select(Review).where(Review.listing_id == listing.id).order_by(Review.reviewed_at.nullslast(), Review.id)).scalars().all()
    seen: set[str] = set()
    for rv in reviews:
        flags = set()
        if rv.text_hash in seen:
            flags.add("duplicate_text")
        seen.add(rv.text_hash)
        elsewhere = db.execute(text("""
            SELECT 1 FROM reviews r JOIN listings l ON l.id = r.listing_id
            WHERE r.text_hash = :h AND r.listing_id <> :lid
              AND (l.canonical_product_id IS DISTINCT FROM :cid OR :cid IS NULL)
            LIMIT 1"""), {"h": rv.text_hash, "lid": listing.id, "cid": listing.canonical_product_id}).first()
        if elsewhere and len(rv.body) > 40:   # short texts ("Good product") legitimately repeat
            flags.add("cross_product_duplicate")
        rv.flags = sorted(flags)
    dated = [rv for rv in reviews if rv.reviewed_at]
    if len(reviews) >= 8:
        for rv in dated:
            window = [x for x in dated if abs((x.reviewed_at - rv.reviewed_at).total_seconds()) <= 12 * 3600]
            if len(window) >= BURST_MIN and len(window) / len(reviews) > 0.5:
                rv.flags = sorted(set(rv.flags) | {"burst"})
    db.flush()


def _sentence_at(body: str, start: int, end: int) -> tuple[int, int]:
    for m in SENTENCE.finditer(body):
        if m.start() <= start and end <= m.end():
            s, e = m.start(), m.end()
            while s < e and body[s].isspace():
                s += 1
            return s, e
    return start, end


def validate_quote(body: str, quote: str, start: int, end: int) -> bool:
    return 0 <= start < end <= len(body) and body[start:end] == quote


def find_mentions(body: str, theme) -> list[tuple[str, int, int]]:
    """(polarity, start, end) per phrase mention. Longest phrases first so
    'no shrinkage' (positive) wins over 'shrinkage' (negative); a negation
    within three words before a phrase flips its polarity."""
    low = body.lower()
    taken: list[tuple[int, int]] = []
    out = []
    phrases = [(p, "positive") for p in theme.positive] + [(p, "negative") for p in theme.negative]
    for phrase, polarity in sorted(phrases, key=lambda x: -len(x[0])):
        for m in re.finditer(r"(?<![a-z0-9])" + re.escape(phrase.lower()) + r"(?![a-z0-9])", low):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            taken.append(m.span())
            before = low[max(0, m.start() - 30): m.start()].split()[-3:]
            if any(w.strip(",.") in NEGATIONS for w in before) and not phrase.split()[0] in NEGATIONS:
                polarity_ = "negative" if polarity == "positive" else "positive"
            else:
                polarity_ = polarity
            out.append((polarity_, m.start(), m.end()))
    return out


def extract_themes(db: Session, listing: Listing) -> int:
    """(Re)build lexicon evidence for a listing's reviews. Idempotent."""
    spec = get_registry().maybe(listing.category_key)
    db.execute(ReviewEvidence.__table__.delete().where(ReviewEvidence.listing_id == listing.id, ReviewEvidence.method == "lexicon"))
    if spec is None:
        return 0
    rows = []
    for rv in db.execute(select(Review).where(Review.listing_id == listing.id)).scalars():
        for theme in spec.review_themes:
            for polarity, s, e in find_mentions(rv.body, theme):
                qs, qe = _sentence_at(rv.body, s, e)
                quote = rv.body[qs:qe]
                assert validate_quote(rv.body, quote, qs, qe)
                rows.append({"review_id": rv.id, "listing_id": listing.id, "theme_key": theme.key, "polarity": polarity,
                             "quote": quote[:1000], "quote_start": qs, "quote_end": qs + len(quote[:1000]), "method": "lexicon",
                             "confidence": 0.6, "created_at": utcnow()})
    if rows:
        db.execute(ReviewEvidence.__table__.insert().values(rows))
    return len(rows)


def evidence_for(db, listing_ids: list[UUID], sq: StructuredQuery) -> dict[UUID, dict[str, QualityEvidence]]:
    spec = get_registry().maybe(sq.category)
    if not listing_ids or spec is None or not sq.qualities:
        return {}
    wanted = {w.key: next((q for q in spec.qualities if q.key == w.key), None) for w in sq.qualities}
    themes = {t for q in wanted.values() if q for t in q.review_themes}
    if not themes:
        return {}
    # pool listings that share a canonical product
    groups = {r.id: r.canonical_product_id for r in db.execute(select(Listing.id, Listing.canonical_product_id).where(Listing.id.in_(listing_ids)))}
    pooled: dict[UUID, list[UUID]] = {lid: [lid] for lid in listing_ids}
    cids = {c for c in groups.values() if c}
    if cids:
        members = defaultdict(list)
        for r in db.execute(select(Listing.id, Listing.canonical_product_id).where(Listing.canonical_product_id.in_(cids))):
            members[r.canonical_product_id].append(r.id)
        for lid, cid in groups.items():
            if cid:
                pooled[lid] = members[cid]
    all_ids = list({x for ids in pooled.values() for x in ids})
    samples = {r.listing_id: r.n for r in db.execute(text("""
        SELECT listing_id, count(*) AS n FROM reviews WHERE listing_id = ANY(:ids) AND cardinality(flags) = 0 GROUP BY listing_id
    """), {"ids": all_ids})}
    ev_rows = db.execute(text("""
        SELECT e.listing_id, e.theme_key, e.polarity, e.quote, e.review_id, r.url, r.reviewed_at, r.rating
        FROM review_evidence e JOIN reviews r ON r.id = e.review_id
        WHERE e.listing_id = ANY(:ids) AND e.theme_key = ANY(:themes) AND cardinality(r.flags) = 0
        ORDER BY r.reviewed_at DESC NULLS LAST
    """), {"ids": all_ids, "themes": list(themes)}).all()
    by_listing = defaultdict(list)
    for row in ev_rows:
        by_listing[row.listing_id].append(row)

    out: dict[UUID, dict[str, QualityEvidence]] = {}
    for lid, members in pooled.items():
        sample = sum(samples.get(m, 0) for m in members)
        if not sample:
            continue
        rows = [r for m in members for r in by_listing.get(m, [])]
        per_quality = {}
        for qkey, quality in wanted.items():
            if quality is None:
                continue
            theme_stats = {}
            pos = neg = 0
            for t in quality.review_themes:
                t_rows = [r for r in rows if r.theme_key == t]
                p_reviews = {r.review_id for r in t_rows if r.polarity == "positive"}
                n_reviews = {r.review_id for r in t_rows if r.polarity == "negative"}
                if not p_reviews and not n_reviews:
                    continue
                theme_stats[t] = {"positive": len(p_reviews), "negative": len(n_reviews),
                                  "quotes": [{"text": r.quote, "polarity": r.polarity, "url": r.url,
                                              "date": r.reviewed_at.isoformat() if r.reviewed_at else None} for r in t_rows[:3]]}
                pos += len(p_reviews)
                neg += len(n_reviews)
            score = (pos + 1) / (pos + neg + 2) if (pos + neg) else None
            per_quality[qkey] = QualityEvidence(score=score, positive=pos, negative=neg, sample=sample, themes=theme_stats)
        out[lid] = per_quality
    return out


def mark_reviews_fetched(db: Session, listing_id: UUID) -> None:
    db.execute(update(Listing).where(Listing.id == listing_id).values(
        raw=text("coalesce(raw, '{}'::jsonb) || jsonb_build_object('reviews_fetched_at', to_jsonb(timezone('utc', now())))")))
