"""
Fixture-only retailer connector for orchestration tests.

Registered by tests under the type key "test_fixture" and unregistered
afterwards; it is not in the connector registry's built-in list, so it
can't be configured in a real deployment. Its "products" are deterministic
fixtures, clearly fake, and never presented as retailer data.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal

from app.discovery.connectors.base import (
    Capabilities, ConnectorError, ConnectorErrorKind, ConnectorStatus, RawListing, RawVariant, RetailerConnector,
    SearchPage, SearchRequest,
)
from app.parsers.base import ParsedAvailability


@dataclass
class Behaviour:
    pages: list[list[RawListing]] = field(default_factory=list)
    fail: ConnectorErrorKind | None = None
    crash: bool = False
    delay: float = 0.0
    status: ConnectorStatus = ConnectorStatus.LIVE
    detail: dict[str, RawListing] = field(default_factory=dict)   # source_product_id -> detailed listing
    offers: dict[str, list] | None = None                          # source_product_id -> [RawVariant]; None = not supported
    gone: set = field(default_factory=set)                          # source ids whose page is 404
    offers_fail: ConnectorErrorKind | None = None
    reviews: dict[str, list] | None = None                         # source_product_id -> [RawReview]; None = not supported
    calls: int = 0
    detail_calls: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


BEHAVIOURS: dict[str, Behaviour] = {}


class FixtureConnector(RetailerConnector):
    type_key = "test_fixture"

    @property
    def b(self) -> Behaviour:
        return BEHAVIOURS.setdefault(self.retailer.key, Behaviour())

    def capabilities(self) -> Capabilities:
        return Capabilities(filters=frozenset({"price_max"}), max_page_size=20, product_detail=bool(self.b.detail), variants=True,
                            offers=self.b.offers is not None, reviews=self.b.reviews is not None)

    def configured_status(self) -> ConnectorStatus:
        return self.b.status

    def search(self, request: SearchRequest, *, deadline=None) -> SearchPage:
        b = self.b
        with b.lock:
            b.calls += 1
        if b.delay:
            end = time.monotonic() + b.delay
            while time.monotonic() < end:
                if deadline is not None and time.monotonic() >= deadline:
                    raise ConnectorError(ConnectorErrorKind.TIMEOUT, "deadline")
                time.sleep(0.02)
        if b.crash:
            raise RuntimeError("connector bug")
        if b.fail:
            raise ConnectorError(b.fail, "fixture failure")
        idx = request.page - 1
        listings = b.pages[idx] if idx < len(b.pages) else []
        if request.price_max is not None:
            listings = [l for l in listings if l.price_min is None or l.price_min <= request.price_max]
        return SearchPage(listings=list(listings), has_more=request.page < len(b.pages), applied_filters=frozenset({"price_max"}))

    def get_offers(self, ref: RawListing, *, deadline=None):
        b = self.b
        if b.offers_fail:
            raise ConnectorError(b.offers_fail, "fixture offers failure")
        if ref.source_product_id in b.gone:
            raise ConnectorError(ConnectorErrorKind.NOT_FOUND, "fixture: product removed")
        return list((b.offers or {}).get(ref.source_product_id, []))

    def get_reviews(self, ref: RawListing, *, deadline=None, limit=50):
        return list((self.b.reviews or {}).get(ref.source_product_id, []))[:limit]

    def get_product(self, ref: RawListing, *, deadline=None) -> RawListing:
        with self.b.lock:
            self.b.detail_calls += 1
        return self.b.detail.get(ref.source_product_id, ref)


def laptop(sid: str, title: str, price: int, **kw) -> RawListing:
    return RawListing(source_product_id=sid, title=title, url=f"https://fixture.invalid/p/{sid}", price_min=Decimal(price),
                      price_max=Decimal(price), currency="INR", availability=ParsedAvailability.IN_STOCK, **kw)


def tee(sid: str, title: str, price: int, sizes=("M", "L"), description=None) -> RawListing:
    return RawListing(
        source_product_id=sid, title=title, url=f"https://fixture.invalid/p/{sid}", price_min=Decimal(price), price_max=Decimal(price),
        currency="INR", availability=ParsedAvailability.IN_STOCK, description=description,
        variants=[RawVariant(f"{sid}-{s}", options={"Size": s}, price=Decimal(price), currency="INR",
                             availability=ParsedAvailability.IN_STOCK) for s in sizes],
    )
