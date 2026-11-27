"""
Persist discovered listings: idempotent, set-based, history-preserving.

upsert_listings() for one retailer:
  1. dedupe the batch by source_product_id (a search can repeat an item
     across pages)
  2. load existing (id, content_hash) for those source ids in one query
  3. unchanged (same hash): only last_fetched_at / last_checked_at move
  4. new/changed: batch-embed, INSERT ... ON CONFLICT (retailer_id,
     source_product_id) DO UPDATE ... RETURNING id
  5. variants: upsert on (listing_id, source_variant_id). Never deleted on
     re-ingest: their ids anchor price history (a deleted variant would
     cascade its observations away)
  6. attribute observations: replaced per (listing, extractor) — they are
     the current evidence; price/availability history lives separately
  7. price_observations: one row per variant (or per listing when it has no
     variants) only when price or availability differs from the latest
     recorded one

Everything for a batch happens in the caller's transaction. Repeated
searches returning the same products insert nothing new (tested).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.discovery.connectors.base import RawListing
from app.models.discovery import AttributeObservation, Listing, ListingVariant, PriceObservation
from app.search.semantic import EMBEDDING_MODEL, embed_texts

_HASH_VERSION = "listing-v1"
_RAW_DESCRIPTION_LIMIT = 4000


@dataclass
class Extracted:
    """What extraction produced for one listing (see app/discovery/extraction)."""
    category_key: str | None = None
    schema_version: int | None = None
    attrs: dict = field(default_factory=dict)                 # attribute summary (best value per key)
    observations: list[dict] = field(default_factory=list)    # rows for attribute_observations (+ "variant_source_id")
    variant_axes: dict[str, dict] = field(default_factory=dict)  # source_variant_id -> canonical axes
    identifiers: dict = field(default_factory=dict)
    extractor: str = "none"
    status: str = "basic"                                     # basic | detailed | failed


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _fit(value: str | None, limit: int) -> str | None:
    return value[:limit] if isinstance(value, str) else value


def _json_default(o):
    if isinstance(o, Decimal):
        return str(o)
    if isinstance(o, datetime):
        return o.isoformat()
    return str(o)


def content_hash(raw: RawListing, ex: Extracted) -> str:
    payload = [
        _HASH_VERSION, EMBEDDING_MODEL, raw.title, raw.brand, raw.description, raw.url, raw.images, raw.price_min, raw.price_max,
        raw.currency, raw.availability.value, raw.seller,
        [(v.source_variant_id, v.title, v.options, v.price, v.availability.value, v.gtin, v.sku) for v in raw.variants],
        ex.category_key, ex.schema_version, ex.attrs, ex.extractor,
    ]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=_json_default, separators=(",", ":")).encode()).hexdigest()


def _raw_payload(raw: RawListing) -> dict:
    """Trimmed source data kept for traceability."""
    return {
        "retailer_category": raw.retailer_category, "tags": raw.tags[:50], "structured": raw.structured,
        "spec_table": raw.spec_table, "identifiers": raw.identifiers, "detail_fetched": raw.detail_fetched,
        "source": raw.raw,
    }


def upsert_listings(db: Session, *, retailer_id: UUID, items: list[tuple[RawListing, Extracted]],
                    source: str = "search", now: datetime | None = None) -> list[UUID]:
    """Returns listing ids in input order (duplicates map to the same id)."""
    now = now or utcnow()
    by_source: dict[str, tuple[RawListing, Extracted]] = {}
    for raw, ex in items:
        by_source.setdefault(raw.source_product_id[:255], (raw, ex))
    if not by_source:
        return []

    existing = {
        r.source_product_id: (r.id, r.content_hash)
        for r in db.execute(
            select(Listing.id, Listing.source_product_id, Listing.content_hash)
            .where(Listing.retailer_id == retailer_id, Listing.source_product_id.in_(list(by_source)))
        )
    }
    hashes = {sid: content_hash(raw, ex) for sid, (raw, ex) in by_source.items()}
    unchanged = [existing[sid][0] for sid in by_source if sid in existing and existing[sid][1] == hashes[sid]]
    changed = [sid for sid in by_source if sid not in existing or existing[sid][1] != hashes[sid]]

    if unchanged:
        db.execute(update(Listing).where(Listing.id.in_(unchanged)).values(last_fetched_at=now, last_checked_at=now, gone_at=None))

    ids: dict[str, UUID] = {sid: existing[sid][0] for sid in by_source if sid in existing}
    if changed:
        embeddings = embed_texts([
            f"{by_source[sid][0].title} {by_source[sid][0].brand or ''} {(by_source[sid][0].description or '')[:1000]}"
            for sid in changed
        ])
        rows = []
        for sid, emb in zip(changed, embeddings):
            raw, ex = by_source[sid]
            rows.append({
                "id": uuid4(), "retailer_id": retailer_id, "source_product_id": sid,
                "category_key": ex.category_key, "schema_version": ex.schema_version,
                "title": _fit(raw.title, 500) or sid, "brand": _fit(raw.brand, 200),
                "description": _fit(raw.description, _RAW_DESCRIPTION_LIMIT), "url": raw.url, "seller": _fit(raw.seller, 200),
                "images": list(raw.images[:12]), "currency": raw.currency, "price_min": raw.price_min, "price_max": raw.price_max,
                "availability": raw.availability.value, "attrs": ex.attrs, "raw": json.loads(json.dumps(_raw_payload(raw), default=_json_default)),
                "content_hash": hashes[sid], "extraction_status": ex.status,
                "embedding": emb, "embedding_model": EMBEDDING_MODEL,
                "first_seen_at": now, "last_fetched_at": now, "last_checked_at": now, "gone_at": None,
            })
        t = Listing.__table__
        stmt = pg_insert(t).values(rows)
        stmt = stmt.on_conflict_do_update(
            constraint="uq_listing_retailer_source",
            set_={c: stmt.excluded[c] for c in (
                "category_key", "schema_version", "title", "brand", "description", "url", "seller", "images", "currency",
                "price_min", "price_max", "availability", "attrs", "raw", "content_hash", "extraction_status", "embedding",
                "embedding_model", "last_fetched_at", "last_checked_at", "gone_at",
            )},
        ).returning(t.c.id, t.c.source_product_id)
        for r in db.execute(stmt):
            ids[r.source_product_id] = r.id
        _write_variants_and_observations(db, [(ids[sid], *by_source[sid]) for sid in changed], now)

    _record_price_changes(db, [(ids[sid], by_source[sid][0]) for sid in changed], source, now)
    return [ids[raw.source_product_id[:255]] for raw, _ in items]


def _write_variants_and_observations(db: Session, rows: list[tuple[UUID, RawListing, Extracted]], now: datetime) -> None:
    vt = ListingVariant.__table__
    variant_rows = []
    for listing_id, raw, ex in rows:
        for v in raw.variants:
            variant_rows.append({
                "id": uuid4(), "listing_id": listing_id, "source_variant_id": v.source_variant_id[:255],
                "title": _fit(v.title, 300), "axes": ex.variant_axes.get(v.source_variant_id, {}), "gtin": _fit(v.gtin, 20),
                "sku": _fit(v.sku, 120), "price": v.price, "currency": v.currency or raw.currency,
                "availability": v.availability.value, "updated_at": now,
            })
    variant_ids: dict[tuple[UUID, str], UUID] = {}
    for i in range(0, len(variant_rows), 1000):
        chunk = variant_rows[i:i + 1000]
        stmt = pg_insert(vt).values(chunk)
        stmt = stmt.on_conflict_do_update(
            constraint="uq_variant_listing_source",
            set_={c: stmt.excluded[c] for c in ("title", "axes", "gtin", "sku", "price", "currency", "availability", "updated_at")},
        ).returning(vt.c.id, vt.c.listing_id, vt.c.source_variant_id)
        for r in db.execute(stmt):
            variant_ids[(r.listing_id, r.source_variant_id)] = r.id

    ot = AttributeObservation.__table__
    for listing_id, _, ex in rows:
        db.execute(ot.delete().where(ot.c.listing_id == listing_id, ot.c.extractor == ex.extractor))
    obs_rows = []
    for listing_id, _, ex in rows:
        for o in ex.observations:
            vsid = o.get("variant_source_id")
            obs_rows.append({
                "listing_id": listing_id, "variant_id": variant_ids.get((listing_id, vsid)) if vsid else None,
                "attribute_key": o["attribute_key"], "raw_value": _fit(o.get("raw_value"), 2000), "value": o["value"],
                "unit": o.get("unit"), "source": o["source"], "method": o["method"], "confidence": o["confidence"],
                "verified": o["verified"], "extractor": ex.extractor, "schema_version": ex.schema_version or 0, "observed_at": now,
            })
    for i in range(0, len(obs_rows), 2000):
        db.execute(ot.insert().values(obs_rows[i:i + 2000]))


def _record_price_changes(db: Session, rows: list[tuple[UUID, RawListing]], source: str, now: datetime) -> int:
    """Append a price observation where price/availability changed."""
    if not rows:
        return 0
    listing_ids = [lid for lid, _ in rows]
    variants = {
        (r.listing_id, r.source_variant_id): r.id
        for r in db.execute(select(ListingVariant.id, ListingVariant.listing_id, ListingVariant.source_variant_id)
                            .where(ListingVariant.listing_id.in_(listing_ids)))
    }
    latest = {
        (r.listing_id, r.variant_id): (r.price, r.availability)
        for r in db.execute(text("""
            SELECT DISTINCT ON (listing_id, variant_id) listing_id, variant_id, price, availability
            FROM price_observations WHERE listing_id = ANY(:ids)
            ORDER BY listing_id, variant_id, observed_at DESC, id DESC
        """), {"ids": listing_ids})
    }
    new_rows = []
    for listing_id, raw in rows:
        points = [(variants.get((listing_id, v.source_variant_id[:255])), v.price, v.currency or raw.currency, v.availability.value)
                  for v in raw.variants] or [(None, raw.price_min, raw.currency, raw.availability.value)]
        for variant_id, price, currency, availability in points:
            price = Decimal(str(price)).quantize(Decimal("0.01")) if price is not None else None
            if latest.get((listing_id, variant_id)) == (price, availability):
                continue
            new_rows.append({"listing_id": listing_id, "variant_id": variant_id, "observed_at": now, "price": price,
                             "currency": currency, "availability": availability, "source": source})
    for i in range(0, len(new_rows), 2000):
        db.execute(PriceObservation.__table__.insert().values(new_rows[i:i + 2000]))
    return len(new_rows)


def mark_gone(db: Session, listing_id: UUID, now: datetime | None = None) -> None:
    """Source says the listing was removed: keep everything, stamp gone_at."""
    db.execute(update(Listing).where(Listing.id == listing_id).values(gone_at=now or utcnow(), availability="unknown"))
