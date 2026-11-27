"""
Per-retailer search cache in Postgres (no Redis): one row per
(retailer, normalised request, page).

  fresh   now < fresh_until               served, no request to the retailer
  stale   fresh_until <= now < stale_until served *labelled stale*, and a
                                          background revalidation is queued
  expired now >= stale_until              treated as a miss

Failures are cached briefly (negative caching, `error_ttl`) so a retailer
that is down isn't hammered by every search; they are reported as
"failed recently", never as an empty result.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.discovery.connectors.base import SearchRequest
from app.models.discovery import QueryCache

ERROR_TTL_SECONDS = 60


def request_key(retailer_key: str, req: SearchRequest) -> dict:
    d = asdict(req)
    d.pop("page", None)
    d.pop("cursor", None)
    d["keywords"] = " ".join(req.keywords.lower().split())
    d["retailer"] = retailer_key
    return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in d.items()}


def query_hash(retailer_key: str, req: SearchRequest) -> str:
    return hashlib.sha256(json.dumps(request_key(retailer_key, req), sort_keys=True).encode()).hexdigest()


def lookup(db: Session, retailer_id: UUID, qhash: str, page: int, now: datetime) -> tuple[QueryCache | None, str]:
    row = db.execute(select(QueryCache).where(
        QueryCache.retailer_id == retailer_id, QueryCache.query_hash == qhash, QueryCache.page == page,
    )).scalar_one_or_none()
    if row is None:
        return None, "miss"
    if now < row.fresh_until:
        return row, "fresh"
    if now < row.stale_until and row.status != "error":
        return row, "stale"
    return row, "expired"


def store(db: Session, *, retailer_id: UUID, qhash: str, page: int, query: dict, status: str, listing_ids: list[UUID],
          has_more: bool, next_cursor, error: dict | None, now: datetime, fresh_seconds: int, stale_seconds: int) -> None:
    if status == "error":
        fresh = stale = now + timedelta(seconds=ERROR_TTL_SECONDS)
    else:
        fresh = now + timedelta(seconds=fresh_seconds)
        stale = now + timedelta(seconds=max(stale_seconds, fresh_seconds))
    values = dict(query=query, status=status, listing_ids=listing_ids, has_more=has_more,
                  next_cursor={"cursor": next_cursor} if next_cursor else None, error=error,
                  fetched_at=now, fresh_until=fresh, stale_until=stale)
    stmt = pg_insert(QueryCache).values(id=uuid4(), retailer_id=retailer_id, query_hash=qhash, page=page, **values)
    db.execute(stmt.on_conflict_do_update(constraint="uq_query_cache_key", set_=values))
