"""
RetailerConnector: query-driven access to one retailer.

Unlike the deck's StoreConnector (pull a whole catalogue), a retailer
connector answers *questions*: search(keywords, filters, page), and
optionally product detail, offers (price/availability) and reviews. Every
connector states what it can do in `capabilities()`; the orchestrator only
asks for what is declared, and filters a connector can't apply server-side
are applied after normalisation instead.

Results come back as RawListing: the retailer's own data, lightly
normalised (Decimal prices, availability enum, variant options as given).
Category attributes are NOT interpreted here: extraction (app/discovery/
extraction) turns structured fields, spec tables and text into validated
attribute observations with provenance. A connector must never invent
data; a field it doesn't have stays None.

Search pages are never "complete": nothing is ever inferred as removed
because it didn't show up in search results.
"""
from __future__ import annotations

import enum
import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, ClassVar
from urllib.parse import urlparse

from app.parsers.base import FetchIssue, ParsedAvailability


class ConnectorStatus(str, enum.Enum):
    LIVE = "live"                                  # configured, access check passed
    AWAITING_CREDENTIALS = "awaiting_credentials"  # needs keys the operator hasn't provided
    DISABLED = "disabled"                          # switched off by the operator
    BLOCKED_BY_POLICY = "blocked_by_policy"        # robots.txt / terms don't permit automated access


@dataclass(frozen=True)
class Capabilities:
    keyword_search: bool = True
    filters: frozenset[str] = frozenset()         # server-side: price_min, price_max, availability, brand, category
    max_page_size: int = 20
    pagination: str = "page"                      # page | cursor | none
    product_detail: bool = False
    variants: bool = False
    offers: bool = False                          # price/availability lookup by reference
    reviews: bool = False
    requires_credentials: bool = False
    structured_attributes: bool = False           # returns spec fields (not just titles)
    freshness: str = "live"                       # live | feed (periodic snapshot) | cached

    def to_dict(self) -> dict:
        return {**self.__dict__, "filters": sorted(self.filters)}


@dataclass
class RawVariant:
    source_variant_id: str
    title: str | None = None
    options: dict[str, str] = field(default_factory=dict)   # retailer option name -> value, as given
    price: Decimal | None = None
    currency: str | None = None
    availability: ParsedAvailability = ParsedAvailability.UNKNOWN
    gtin: str | None = None
    sku: str | None = None


@dataclass
class RawReview:
    source_review_id: str
    body: str
    rating: float | None = None        # already on a 0–5 scale
    title: str | None = None
    author: str | None = None          # hashed before storage
    verified_purchase: bool | None = None
    reviewed_at: Any = None            # datetime | None
    url: str | None = None


@dataclass
class RawListing:
    source_product_id: str
    title: str
    url: str
    brand: str | None = None
    description: str | None = None
    images: list[str] = field(default_factory=list)
    price_min: Decimal | None = None
    price_max: Decimal | None = None
    currency: str | None = None
    availability: ParsedAvailability = ParsedAvailability.UNKNOWN
    seller: str | None = None
    retailer_category: str | None = None           # the retailer's own product type / breadcrumb
    tags: list[str] = field(default_factory=list)
    variants: list[RawVariant] = field(default_factory=list)
    structured: dict[str, Any] = field(default_factory=dict)  # labelled fields from an API/feed (name -> value)
    spec_table: dict[str, str] = field(default_factory=dict)  # labelled rows from a product page
    identifiers: dict[str, str] = field(default_factory=dict) # gtin / mpn / model
    reviews: list[RawReview] = field(default_factory=list)
    detail_fetched: bool = False                    # spec_table/description come from the product page
    raw: dict | None = None                         # source payload (trimmed) for traceability


@dataclass
class SearchRequest:
    keywords: str
    page: int = 1
    page_size: int = 20
    cursor: str | None = None
    price_min: Decimal | None = None
    price_max: Decimal | None = None
    category: str | None = None                     # our category key (connector maps it if it can)


@dataclass
class SearchPage:
    listings: list[RawListing]
    has_more: bool = False
    next_cursor: str | None = None
    issues: list[FetchIssue] = field(default_factory=list)
    skipped_malformed: int = 0
    total_estimate: int | None = None
    applied_filters: frozenset[str] = frozenset()   # which request filters the retailer applied server-side


class ConnectorErrorKind(str, enum.Enum):
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"        # 5xx / transport / timeout after retries
    TIMEOUT = "timeout"
    AUTH = "auth"                      # credentials rejected
    BLOCKED = "blocked"                # policy / robots / SSRF guard
    MALFORMED = "malformed"            # response isn't the documented shape
    NOT_SUPPORTED = "not_supported"
    NOT_FOUND = "not_found"            # the product itself is gone (404 on its page)


class ConnectorError(Exception):
    def __init__(self, kind: ConnectorErrorKind, detail: str, *, retry_after: float | None = None):
        super().__init__(f"{kind.value}: {detail}")
        self.kind, self.detail, self.retry_after = kind, detail, retry_after


@dataclass
class ConnectorHealth:
    status: ConnectorStatus
    detail: str = ""
    checked_at: float = field(default_factory=time.time)
    latency_ms: float | None = None


@dataclass
class RetailerConfig:
    """What a connector instance is built from (a `retailers` row)."""
    id: Any
    key: str
    name: str
    connector_type: str
    base_url: str
    region: str | None = "IN"
    currency: str | None = "INR"
    categories: tuple[str, ...] = ()
    policy: dict = field(default_factory=dict)
    status: str = "disabled"

    @property
    def host(self) -> str:
        return (urlparse(self.base_url).hostname or "").lower()

    def credential(self, name: str) -> str | None:
        """Credentials come from the environment only, named in policy
        (e.g. {"credentials": {"token": "FLIPKART_AFFILIATE_TOKEN"}}). They
        are never stored in the database or logged."""
        env = (self.policy.get("credentials") or {}).get(name)
        return os.environ.get(env) if env else None

    @classmethod
    def from_row(cls, row) -> "RetailerConfig":
        return cls(id=row.id, key=row.key, name=row.name, connector_type=row.connector_type, base_url=row.base_url,
                   region=row.region, currency=row.currency, categories=tuple(row.categories or ()),
                   policy=dict(row.policy or {}), status=row.status)


class RetailerConnector(ABC):
    type_key: ClassVar[str]

    def __init__(self, retailer: RetailerConfig, *, timeout: float = 8.0, user_agent: str = "ShopDeckBot/0.2", fetcher=None):
        self.retailer = retailer
        self.timeout = timeout
        self.user_agent = user_agent
        self._fetcher = fetcher

    @abstractmethod
    def capabilities(self) -> Capabilities: ...

    @abstractmethod
    def configured_status(self) -> ConnectorStatus:
        """Static readiness: credentials present? policy permits? No network."""

    @abstractmethod
    def search(self, request: SearchRequest, *, deadline: float | None = None) -> SearchPage: ...

    def get_product(self, ref: RawListing, *, deadline: float | None = None) -> RawListing:
        raise ConnectorError(ConnectorErrorKind.NOT_SUPPORTED, "product detail not supported")

    def get_offers(self, ref: RawListing, *, deadline: float | None = None) -> list[RawVariant]:
        raise ConnectorError(ConnectorErrorKind.NOT_SUPPORTED, "offer lookup not supported")

    def get_reviews(self, ref: RawListing, *, deadline: float | None = None, limit: int = 50) -> list[RawReview]:
        raise ConnectorError(ConnectorErrorKind.NOT_SUPPORTED, "reviews not supported")

    def health(self, *, deadline: float | None = None) -> ConnectorHealth:
        return ConnectorHealth(self.configured_status())

    def close(self) -> None:
        if self._fetcher is not None:
            self._fetcher.close()
