"""
Conservative entity resolution across listings.

Candidate generation (cheap, recall-oriented), restricted to the same
category and to listings not marked gone:
  * identical GTIN (listing identifiers or any variant barcode)
  * identical brand + MPN/model
  * title trigram similarity >= CANDIDATE_TRGM, plus the nearest embeddings

Validation (strict, precision-oriented), first rule that applies wins:
  1. brands both known and different                 -> similar (never merged)
  2. an IDENTITY attribute verified on both sides and
     different (16GB vs 32GB RAM, 15.6" vs 14")      -> similar
  3. same GTIN                                       -> same_product, accepted
  4. same brand + MPN/model                          -> same_product, accepted
  5. same brand, every identity attribute of the
     category verified and equal on both, titles
     similar (>= SAME_TRGM)                           -> same_product, PROPOSED
  6. as 5 but a VARIANT attribute (colour) differs   -> variant, proposed
  7. titles similar (>= CANDIDATE_TRGM)              -> similar, proposed
Only accepted decisions link listings to a canonical product; proposed ones
are shown as "possibly the same product" and wait for a person
(POST /discover/matches/{id}). A rejected decision unlinks what it linked.
Similar names alone never merge two products.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.discovery.categories import Role, get_registry
from app.discovery.persistence import utcnow
from app.models.discovery import CanonicalProduct, Listing, ListingVariant, MatchDecision

MATCHER_ID = "system:match-v1"
CANDIDATE_TRGM = 0.45
SAME_TRGM = 0.6
NO_IDENTITY_TRGM = 0.75
MAX_CANDIDATES = 12


@dataclass
class Decision:
    outcome: str        # same_product | variant | similar
    status: str         # accepted | proposed
    confidence: float
    signals: dict


def _identifiers(listing: Listing, variant_gtins: dict) -> dict:
    ids = dict(((listing.raw or {}).get("identifiers") or {}))
    gtins = set(variant_gtins.get(listing.id, ()))
    if ids.get("gtin"):
        gtins.add(ids["gtin"])
    return {"gtins": {g.strip() for g in gtins if g and g.strip()}, "mpn": (ids.get("mpn") or ids.get("model") or "").strip().lower() or None}


def _variant_gtins(db: Session, listing_ids) -> dict:
    out: dict = {}
    for lid, gtin in db.execute(select(ListingVariant.listing_id, ListingVariant.gtin)
                                .where(ListingVariant.listing_id.in_(list(listing_ids)), ListingVariant.gtin.isnot(None))):
        out.setdefault(lid, set()).add(gtin)
    return out


def _verified(attrs: dict, key: str):
    e = (attrs or {}).get(key) or {}
    return e.get("v") if e.get("verified") else None


def decide(a: Listing, b: Listing, ids_a: dict, ids_b: dict, title_sim: float) -> Decision | None:
    spec = get_registry().maybe(a.category_key)
    signals: dict = {"title_similarity": round(title_sim, 3)}
    brand_a, brand_b = (a.brand or "").strip().lower(), (b.brand or "").strip().lower()
    if brand_a and brand_b and brand_a != brand_b:
        return Decision("similar", "proposed", 0.3, {**signals, "brand": [brand_a, brand_b]}) if title_sim >= CANDIDATE_TRGM else None

    identity = [x.key for x in spec.attributes if x.role is Role.IDENTITY] if spec else []
    variant_keys = [x.key for x in spec.attributes if x.role is Role.VARIANT] if spec else []
    conflicts = {k: [_verified(a.attrs, k), _verified(b.attrs, k)] for k in identity
                 if _verified(a.attrs, k) is not None and _verified(b.attrs, k) is not None and _verified(a.attrs, k) != _verified(b.attrs, k)}
    if conflicts:
        return Decision("similar", "proposed", 0.4, {**signals, "identity_conflicts": conflicts})

    shared_gtin = ids_a["gtins"] & ids_b["gtins"]
    if shared_gtin:
        return Decision("same_product", "accepted", 0.99, {**signals, "gtin": sorted(shared_gtin)[0]})
    if ids_a["mpn"] and ids_a["mpn"] == ids_b["mpn"] and brand_a and brand_a == brand_b:
        return Decision("same_product", "accepted", 0.95, {**signals, "brand": brand_a, "mpn": ids_a["mpn"]})

    all_identity_equal = all(
        _verified(a.attrs, k) is not None and _verified(a.attrs, k) == _verified(b.attrs, k) for k in identity)
    # Categories without identity attributes (apparel) can only lean on the
    # title, so they need a stricter title match.
    needed = SAME_TRGM if identity else NO_IDENTITY_TRGM
    distinct = _distinct_model_tokens(a.title, b.title, spec)
    if distinct:
        # "TRASKO White Running Shoes" vs "RELTO White Running Shoes": each title
        # has a word the other lacks that isn't a colour/size -> different models.
        return Decision("similar", "proposed", 0.35, {**signals, "distinct_tokens": distinct}) if title_sim >= CANDIDATE_TRGM else None
    if brand_a and brand_a == brand_b and all_identity_equal and title_sim >= needed:
        diff_variant = {k: [_verified(a.attrs, k), _verified(b.attrs, k)] for k in variant_keys
                        if _single(_verified(a.attrs, k)) is not None and _single(_verified(b.attrs, k)) is not None
                        and _single(_verified(a.attrs, k)) != _single(_verified(b.attrs, k))}
        if diff_variant:
            return Decision("variant", "proposed", 0.6, {**signals, "variant_differs": diff_variant})
        return Decision("same_product", "proposed", 0.7, {**signals, "brand": brand_a, "identity": identity})
    if title_sim >= CANDIDATE_TRGM:
        missing = [k for k in identity if _verified(a.attrs, k) is None or _verified(b.attrs, k) is None]
        return Decision("similar", "proposed", 0.3, {**signals, "identity_unknown": missing})
    return None


_TOKEN = re.compile(r"[a-z0-9]+")


def _distinct_model_tokens(title_a: str, title_b: str, spec) -> list[list[str]]:
    """Words unique to each title, ignoring variant vocabulary (colour/size
    names and their synonyms). Returns [only_a, only_b] when BOTH sides have
    such a word, else []."""
    variant_words: set[str] = set()
    if spec:
        for attr in spec.attributes:
            if attr.role is Role.VARIANT:
                for v in attr.values:
                    variant_words |= set(_TOKEN.findall(v.lower().replace("_", " ")))
                for phrases in attr.synonyms.values():
                    for p in phrases:
                        variant_words |= set(_TOKEN.findall(p.lower()))
    ta, tb = set(_TOKEN.findall(title_a.lower())), set(_TOKEN.findall(title_b.lower()))
    only_a, only_b = sorted(ta - tb - variant_words), sorted(tb - ta - variant_words)
    return [only_a, only_b] if only_a and only_b else []


def _single(v):
    if isinstance(v, list):
        return v[0] if len(v) == 1 else None
    return v


def candidates(db: Session, listing: Listing) -> list[tuple[Listing, float]]:
    """Nearest embeddings (HNSW) plus exact GTIN matches; trigram similarity
    is then computed only for those rows. A trigram `%` scan over the whole
    category was measured at ~45 ms per listing on 1.1k near-identical laptop
    titles (seq scan, most rows pass the threshold) vs ~3 ms for the HNSW
    arm (bench/README.md), so it is only the fallback for listings without
    an embedding."""
    has_vec = listing.embedding is not None
    gtin = ((listing.raw or {}).get("identifiers") or {}).get("gtin")
    rows = db.execute(text(f"""
        SELECT c.id, similarity(l.title, :title) AS sim
        FROM (
          (SELECT id FROM listings
           WHERE category_key = :cat AND id <> :id AND gone_at IS NULL AND embedding IS NOT NULL
                 AND embedding_model = :model AND CAST(:has_vec AS boolean)
           ORDER BY embedding <=> (SELECT embedding FROM listings WHERE id = :id) LIMIT :n)
          UNION
          (SELECT lv.listing_id FROM listing_variants lv
           JOIN listing_variants mine ON mine.gtin = lv.gtin AND mine.listing_id = :id
           WHERE lv.listing_id <> :id)
          UNION
          (SELECT id FROM listings WHERE CAST(:gtin AS text) IS NOT NULL AND id <> :id
                                     AND (raw -> 'identifiers' ->> 'gtin') = CAST(:gtin AS text))
          {'' if has_vec else '''UNION
          (SELECT id FROM listings WHERE category_key = :cat AND id <> :id AND gone_at IS NULL AND title % :title
           ORDER BY similarity(title, :title) DESC LIMIT :n)'''}
        ) c JOIN listings l ON l.id = c.id
        WHERE l.category_key = :cat AND l.gone_at IS NULL
    """), {"title": listing.title, "cat": listing.category_key, "id": listing.id, "n": MAX_CANDIDATES,
           "model": listing.embedding_model, "has_vec": has_vec, "gtin": gtin}).all()
    sims = {r.id: float(r.sim) for r in rows}
    if not sims:
        return []
    found = db.execute(select(Listing).where(Listing.id.in_(list(sims)))).scalars().all()
    return [(l, sims[l.id]) for l in found]


def match_listings(db: Session, listing_ids: list[UUID]) -> dict[str, int]:
    """Decide matches for the given listings (typically just upserted).
    Idempotent: re-running updates system decisions but never overrides a
    person's correction (status corrected/rejected by a user)."""
    import uuid

    stats = {"same_product": 0, "variant": 0, "similar": 0, "linked": 0}
    db.execute(text("SELECT set_limit(:t)"), {"t": CANDIDATE_TRGM})
    listings = db.execute(select(Listing).where(Listing.id.in_(listing_ids), Listing.category_key.isnot(None))).scalars().all()
    pairs = [(l, other, sim) for l in listings for other, sim in candidates(db, l)]
    gtins = _variant_gtins(db, {l.id for l in listings} | {o.id for _, o, _ in pairs})
    decided: dict[tuple, tuple] = {}
    for a, b, sim in pairs:
        d = decide(a, b, _identifiers(a, gtins), _identifiers(b, gtins), sim)
        if d is not None:
            key = tuple(sorted([a.id, b.id]))
            decided.setdefault(key, (d, a, b))
    human = set()
    if decided:
        human = {(r.left_listing_id, r.right_listing_id) for r in db.execute(
            select(MatchDecision.left_listing_id, MatchDecision.right_listing_id)
            .where(MatchDecision.left_listing_id.in_([k[0] for k in decided]), ~MatchDecision.decided_by.startswith("system:")))}
    # Upsert in a fixed (left, right) order so concurrent matchers take row
    # locks in the same order and can't deadlock each other.
    for (left, right) in sorted(decided):
        if (left, right) in human:
            continue   # a person decided; never overridden
        d, a, b = decided[(left, right)]
        now = utcnow()
        stmt = pg_insert(MatchDecision).values(id=uuid.uuid4(), left_listing_id=left, right_listing_id=right, outcome=d.outcome,
                                               status=d.status, confidence=d.confidence, signals=d.signals, decided_by=MATCHER_ID,
                                               created_at=now, updated_at=now)
        db.execute(stmt.on_conflict_do_update(constraint="uq_match_pair", set_={
            "outcome": d.outcome, "status": d.status, "confidence": d.confidence, "signals": d.signals, "updated_at": now}))
        stats[d.outcome] += 1
        if d.outcome == "same_product" and d.status == "accepted":
            link(db, a, b)
            stats["linked"] += 1
    return stats


def link(db: Session, a: Listing, b: Listing) -> CanonicalProduct:
    """Put both listings under one canonical product (creating it from the
    better-described listing when neither has one)."""
    canonical = a.canonical_product or b.canonical_product
    if canonical is None:
        src = a if len(a.attrs or {}) >= len(b.attrs or {}) else b
        spec = get_registry().maybe(src.category_key)
        identity = {x.key for x in spec.attributes if x.role is Role.IDENTITY} if spec else set()
        canonical = CanonicalProduct(category_key=src.category_key, schema_version=src.schema_version or (spec.version if spec else 1),
                                     brand=src.brand, title=src.title[:500],
                                     attrs={k: v for k, v in (src.attrs or {}).items() if k in identity and v.get("verified")},
                                     embedding=src.embedding, embedding_model=src.embedding_model)
        db.add(canonical)
        db.flush()
    for l in (a, b):
        if l.canonical_product_id != canonical.id:
            if l.canonical_product_id is not None and l.canonical_product_id != canonical.id:
                # merging two canonical groups: move the whole other group
                db.execute(text("UPDATE listings SET canonical_product_id = :new WHERE canonical_product_id = :old"),
                           {"new": canonical.id, "old": l.canonical_product_id})
            l.canonical_product_id = canonical.id
    return canonical


def correct(db: Session, decision: MatchDecision, *, outcome: str, accept: bool, user_id: UUID) -> MatchDecision:
    """A person's correction. Accepting same_product links the pair;
    anything else unlinks the right-hand listing if this pair was the link."""
    if outcome not in ("same_product", "variant", "similar", "unrelated"):
        raise ValueError("invalid outcome")
    a, b = db.get(Listing, decision.left_listing_id), db.get(Listing, decision.right_listing_id)
    decision.outcome, decision.status = outcome, ("accepted" if accept else "rejected")
    decision.decided_by, decision.updated_at = f"user:{user_id}", utcnow()
    if accept and outcome == "same_product":
        link(db, a, b)
    elif a.canonical_product_id and a.canonical_product_id == b.canonical_product_id:
        b.canonical_product_id = None
    return decision
