"""
Build product knowledge documents for data that existed before this
feature (new data is synced automatically after every refresh and search).

    python -m app.knowledge.backfill              # every store and every listing
    python -m app.knowledge.backfill --stores     # deck catalogues only
    python -m app.knowledge.backfill --listings   # discovery listings only

Safe to re-run: unchanged products are skipped by content hash. It writes
to whatever DATABASE_URL points at, so check that first.
"""
from __future__ import annotations

import argparse

from sqlalchemy import select

from app.database.session import SessionLocal
from app.knowledge.sync import SyncStats, sync_listing_documents, sync_store_documents


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stores", action="store_true", help="only deck catalogues")
    parser.add_argument("--listings", action="store_true", help="only discovery listings")
    args = parser.parse_args(argv)
    both = not args.stores and not args.listings

    from app.models.discovery import Listing
    from app.models.store import Store

    with SessionLocal() as s:
        if both or args.stores:
            for store_id, name in s.execute(select(Store.id, Store.name).order_by(Store.created_at)).all():
                stats = sync_store_documents(s, store_id)
                print(f"store {name}: {stats.to_dict()}")
        if both or args.listings:
            ids = s.execute(select(Listing.id)).scalars().all()
            total = SyncStats()
            for start in range(0, len(ids), 500):
                total.add(sync_listing_documents(s, ids[start:start + 500]))
            print(f"listings ({len(ids)}): {total.to_dict()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
