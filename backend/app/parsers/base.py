"""
Every store, regardless of platform, must be reduced to this shape before
anything else in the app (DB, search, UI) is allowed to touch it. Search
and ranking never know or care whether a product came from Shopify or a
hand-rolled HTML page.

Add a new store platform by writing a new StoreConnector subclass, not by
touching search, the API, or the DB layer.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum


class ParsedAvailability(str, Enum):
    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"
    UNKNOWN = "unknown"


@dataclass
class NormalizedVariant:
    label: str
    size: str | None = None
    color: str | None = None
    price: float | None = None
    availability: ParsedAvailability = ParsedAvailability.UNKNOWN
    source_variant_id: str | None = None


@dataclass
class NormalizedProduct:
    source_id: str          # stable ID within the store (SKU, handle, etc.)
    name: str
    price: float | None
    currency: str | None
    images: list[str] = field(default_factory=list)
    product_url: str = ""
    availability: ParsedAvailability = ParsedAvailability.UNKNOWN
    description: str | None = None
    brand: str | None = None
    tags: list[str] = field(default_factory=list)
    variants: list[NormalizedVariant] = field(default_factory=list)
    raw_attributes: dict | None = None


class StoreUnavailable(Exception):
    """Raised when a store can't be reached or parsed at all. Callers must
    catch this per-store and continue — one dead store can never take down
    a refresh of the whole deck."""


class UnsupportedStore(Exception):
    """Raised when a connector positively determines it cannot handle this
    URL (e.g. no product data found in any known shape)."""


@dataclass
class ConnectionCheckResult:
    ok: bool
    store_name: str | None = None
    logo_url: str | None = None
    banner_url: str | None = None
    accent_color: str | None = None
    detail: str | None = None


class StoreConnector(ABC):
    """
    Base class for all store connectors. A connector's only job is:

        raw store data  ->  list[NormalizedProduct]

    Implementations must be defensive — a single malformed product must
    never abort parsing of the rest of the catalogue.
    """

    def __init__(self, store_url: str, *, timeout: float = 10.0, user_agent: str = "ShopDeckBot/0.1"):
        self.store_url = store_url
        self.timeout = timeout
        self.user_agent = user_agent

    @abstractmethod
    def check(self) -> ConnectionCheckResult:
        """Lightweight reachability + platform-detection check, used during
        the 'Connecting... / Checking store...' stage of Add Store."""
        raise NotImplementedError

    @abstractmethod
    def fetch_products(self, *, limit: int) -> list[NormalizedProduct]:
        """Full parse. Raises StoreUnavailable on total failure. Individual
        bad products should be skipped (and logged), not raised."""
        raise NotImplementedError
