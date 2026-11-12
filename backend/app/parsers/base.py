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


class FetchIssueKind(str, Enum):
    HTTP_ERROR = "http_error"          # transport failure (timeout, reset, DNS) after the first page
    BAD_STATUS = "bad_status"          # non-200 response on a page after the first
    RATE_LIMITED = "rate_limited"      # 429 / GitHub 403 rate-limit response
    MALFORMED_PAGE = "malformed_page"  # 200 response whose body isn't the expected shape
    PAGE_FAILED = "page_failed"        # a JSON-LD product page couldn't be fetched (5xx, transport error)
    LIMIT_REACHED = "limit_reached"    # stopped at max_products_per_store / crawl budget before reaching the end


@dataclass
class FetchIssue:
    kind: FetchIssueKind
    detail: str
    url: str | None = None

    def to_dict(self) -> dict:
        return {"kind": self.kind.value, "detail": self.detail, "url": self.url}


@dataclass
class FetchResult:
    """
    What a connector actually saw, including whether it saw *everything*.

    `complete=True` is a claim that `products` is the source's entire
    catalogue (within what the connector can discover), so anything not in
    it may be treated as delisted. A connector must report `complete=False`
    whenever it stopped early for any reason — a failed page, a rate limit,
    or our own product/crawl limit — because the products it didn't reach
    are unknown, not gone.

    An empty list with `complete=True` means "the source answered and
    listed nothing"; with `complete=False` it means "we couldn't tell".
    Total failure (nothing could be fetched) is still signalled by raising
    StoreUnavailable, as before.
    """
    products: list[NormalizedProduct]
    complete: bool
    errors: list[FetchIssue] = field(default_factory=list)
    pages_fetched: int = 0
    skipped_malformed: int = 0
    # Where a resumed fetch would continue (e.g. {"next_page": 3}). Diagnostic
    # only today; the durable job queue (P0.2) is what would act on it.
    checkpoint: dict | None = None
    stats: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        # The invariant that keeps partial results from passing as successful ones.
        if self.complete and self.errors:
            raise ValueError("A FetchResult with errors cannot be complete")

    def diagnostics(self) -> dict:
        return {
            "complete": self.complete,
            "products_returned": len(self.products),
            "pages_fetched": self.pages_fetched,
            "skipped_malformed": self.skipped_malformed,
            "errors": [e.to_dict() for e in self.errors],
            "checkpoint": self.checkpoint,
            **({"stats": self.stats} if self.stats else {}),
        }

    def summary(self) -> str:
        if not self.errors:
            return "complete"
        return "; ".join(f"{e.kind.value}: {e.detail}" for e in self.errors[:3]) + (
            f" (+{len(self.errors) - 3} more)" if len(self.errors) > 3 else ""
        )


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
    def fetch_products(self, *, limit: int) -> FetchResult:
        """Full parse. Raises StoreUnavailable on total failure (nothing
        fetched). Stopping early for any reason must return complete=False
        with an explanatory FetchIssue; individual bad products are skipped
        and counted in `skipped_malformed`, not raised."""
        raise NotImplementedError
