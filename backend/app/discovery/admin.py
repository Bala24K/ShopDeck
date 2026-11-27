"""
Operator CLI for discovery retailers.

    python -m app.discovery.admin list
    python -m app.discovery.admin add-shopify https://store.example --name "Store" --categories apparel,footwear [--currency INR] [--mode predictive|catalogue]
    python -m app.discovery.admin add-flipkart
    python -m app.discovery.admin add-amazon
    python -m app.discovery.admin check-access <key>
    python -m app.discovery.admin set-status <key> live|disabled

A Shopify store is added as `live` only if its robots.txt allows every path
the connector will request; otherwise `blocked_by_policy`, with the rule
that blocked it recorded in access_check. Terms-of-service review is the
operator's responsibility and is recorded as still required.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from urllib.parse import urlparse

from sqlalchemy import select

from app.database.session import SessionLocal
from app.discovery.access import check_access
from app.discovery.categories import get_registry
from app.models.discovery import Retailer


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def add_shopify(db, url: str, *, name: str | None, categories: list[str], currency: str = "INR", region: str = "IN",
                mode: str = "predictive", access_checker=check_access) -> Retailer:
    from app.discovery.connectors.shopify import ACCESS_PATHS

    parsed = urlparse(url if "://" in url else "https://" + url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("a Shopify store URL must be https://<host>")
    reg = get_registry()
    unknown = [c for c in categories if reg.maybe(c) is None]
    if unknown:
        raise ValueError(f"unknown categories {unknown}")
    base = f"https://{parsed.hostname}"
    paths = [p for p in ACCESS_PATHS if mode == "catalogue" or not p.startswith("/products.json")]
    if mode == "catalogue":
        paths = [p for p in paths if not p.startswith("/search")]
    record = access_checker(base, paths)
    key = f"shopify:{parsed.hostname.removeprefix('www.')}"
    row = db.execute(select(Retailer).where(Retailer.key == key)).scalar_one_or_none() or Retailer(key=key)
    row.name, row.connector_type, row.base_url = name or parsed.hostname, "shopify", base
    row.region, row.currency, row.categories = region, currency, categories
    row.policy = {**(row.policy or {}), "search_mode": mode}
    row.access_check, row.access_checked_at, row.updated_at = record, _now(), _now()
    row.status = "live" if record.get("allowed") else "blocked_by_policy"
    blocked = [f"{p}: {r['rule']}" for p, r in record.get("paths", {}).items() if not r["allowed"]]
    row.status_detail = None if record.get("allowed") else ("robots.txt disallows " + "; ".join(blocked) if blocked else record.get("robots"))
    db.add(row)
    db.commit()
    return row


def add_placeholder(db, key: str, name: str, connector_type: str, base_url: str, detail: str) -> Retailer:
    row = db.execute(select(Retailer).where(Retailer.key == key)).scalar_one_or_none() or Retailer(key=key)
    row.name, row.connector_type, row.base_url, row.region, row.currency = name, connector_type, base_url, "IN", "INR"
    row.categories, row.status, row.status_detail, row.updated_at = [], "awaiting_credentials", detail, _now()
    db.add(row)
    db.commit()
    return row


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.discovery.admin")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    a = sub.add_parser("add-shopify")
    a.add_argument("url")
    a.add_argument("--name")
    a.add_argument("--categories", default="")
    a.add_argument("--currency", default="INR")
    a.add_argument("--mode", choices=["predictive", "catalogue"], default="predictive")
    sub.add_parser("add-flipkart")
    sub.add_parser("add-amazon")
    c = sub.add_parser("check-access")
    c.add_argument("key")
    s = sub.add_parser("set-status")
    s.add_argument("key")
    s.add_argument("status", choices=["live", "disabled"])
    args = ap.parse_args(argv)

    with SessionLocal() as db:
        from app.discovery.search import ensure_categories
        ensure_categories(db)
        if args.cmd == "list":
            for r in db.execute(select(Retailer).order_by(Retailer.key)).scalars():
                print(f"{r.key:40} {r.status:22} {r.connector_type:18} {','.join(r.categories or []) or '(any)'}  {r.status_detail or ''}")
        elif args.cmd == "add-shopify":
            cats = [c.strip() for c in args.categories.split(",") if c.strip()]
            row = add_shopify(db, args.url, name=args.name, categories=cats, currency=args.currency, mode=args.mode)
            print(json.dumps({"key": row.key, "status": row.status, "detail": row.status_detail, "access_check": row.access_check}, indent=2))
        elif args.cmd == "add-flipkart":
            from app.discovery.connectors.flipkart import DEFAULT_CREDENTIALS
            row = add_placeholder(db, "flipkart", "Flipkart", "flipkart_affiliate", "https://www.flipkart.com",
                                  f"needs {DEFAULT_CREDENTIALS['id']} and {DEFAULT_CREDENTIALS['token']}; built from docs, not verified live")
            print(row.key, row.status)
        elif args.cmd == "add-amazon":
            from app.discovery.connectors.amazon import STATUS_DETAIL
            row = add_placeholder(db, "amazon-in", "Amazon India", "amazon_creators", "https://www.amazon.in", STATUS_DETAIL)
            print(row.key, row.status)
        elif args.cmd == "check-access":
            row = db.execute(select(Retailer).where(Retailer.key == args.key)).scalar_one()
            if row.connector_type != "shopify":
                print("access checks apply to website connectors only", file=sys.stderr)
                return 1
            row = add_shopify(db, row.base_url, name=row.name, categories=list(row.categories or []), currency=row.currency or "INR",
                              mode=(row.policy or {}).get("search_mode", "predictive"))
            print(row.status, row.status_detail or "")
        elif args.cmd == "set-status":
            row = db.execute(select(Retailer).where(Retailer.key == args.key)).scalar_one()
            if args.status == "live" and row.connector_type == "shopify" and not (row.access_check or {}).get("allowed"):
                print("refusing: the last access check did not allow this store", file=sys.stderr)
                return 1
            row.status, row.updated_at = args.status, _now()
            db.commit()
            print(row.key, row.status)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
