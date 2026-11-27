"""
Shopify storefront connector (query-driven, no credentials).

Uses Shopify's public storefront endpoints, the same ones a store's own
search box and product pages call:

  search    GET /search/suggest.json?q=..&resources[type]=product&resources[limit]=10
            (Predictive Search API; at most 10 products, no pagination)
  detail    GET /products/{handle}.js
            (Ajax Product API: variants with option values, prices in minor
            units, per-variant availability, description HTML)

Catalogue mode (policy {"search_mode": "catalogue"}) is for small merchants
whose predictive search is unavailable: it pages /products.json (250 per
page, capped by discovery_max_pages) and keeps products matching the
keywords. It is selective ingestion of one small store, never used for a
large catalogue.

The retailer is enabled only if its robots.txt allows these paths (see
app/discovery/access.py; ACCESS_PATHS). Prices are in the store's currency,
which the storefront JSON doesn't state; the retailer row's `currency` is
used and must be set when the retailer is added.
"""
from __future__ import annotations

import html
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, urlencode, urlparse

import httpx
from bs4 import BeautifulSoup

from app.discovery.connectors.base import (
    Capabilities, ConnectorError, ConnectorErrorKind, ConnectorHealth, ConnectorStatus, RawListing, RawReview, RawVariant,
    RetailerConnector, SearchPage, SearchRequest,
)
from app.discovery.connectors.registry import register
from app.parsers.base import FetchIssue, FetchIssueKind, ParsedAvailability
from app.parsers.http import HostCoolingDown, HttpFetcher, retry_after_seconds

ACCESS_PATHS = ["/search/suggest.json?q=test&resources[type]=product", "/products/example.js", "/products.json"]
_STATUS = {s.value: s for s in ConnectorStatus}


def _money(value) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value).replace(",", ""))
    except InvalidOperation:
        return None


def _cents(value) -> Decimal | None:
    m = _money(value)
    return (m / 100).quantize(Decimal("0.01")) if m is not None else None


def _tags(value) -> list[str]:
    if isinstance(value, list):
        return [str(t).strip() for t in value if str(t).strip()]
    if isinstance(value, str):
        # predictive search sometimes returns a Python-list-looking string
        return [t.strip(" '\"") for t in value.strip("[]").split(",") if t.strip(" '\"")]
    return []


def html_to_text(raw: str | None) -> str | None:
    if not raw:
        return None
    text = BeautifulSoup(raw, "lxml").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", html.unescape(text)).strip() or None


def spec_rows_from_html(raw: str | None) -> dict[str, str]:
    """Labelled rows from a product description: <table> rows (th/td or
    td/td) and "Label: value" list items or paragraphs."""
    if not raw:
        return {}
    soup = BeautifulSoup(raw, "lxml")
    rows: dict[str, str] = {}
    for tr in soup.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
        if len(cells) == 2 and 0 < len(cells[0]) <= 40 and cells[1]:
            rows.setdefault(cells[0].rstrip(":"), cells[1][:300])
    for el in soup.find_all(["li", "p"]):
        text = el.get_text(" ", strip=True)
        m = re.match(r"^([A-Za-z][A-Za-z /&()\-]{1,38}?)\s*[:\-–]\s+(.{1,200})$", text)
        if m:
            rows.setdefault(m.group(1).strip(), m.group(2).strip())
    return rows


@register
class ShopifyConnector(RetailerConnector):
    type_key = "shopify"

    def __init__(self, retailer, **kw):
        super().__init__(retailer, **kw)
        self.mode = retailer.policy.get("search_mode", "predictive")

    @property
    def fetcher(self) -> HttpFetcher:
        if self._fetcher is None:
            h = self.retailer.host
            alt = h[4:] if h.startswith("www.") else "www." + h     # stores often redirect apex <-> www
            self._fetcher = HttpFetcher(timeout=self.timeout, headers={"User-Agent": self.user_agent, "Accept": "application/json"},
                                        allowed_hosts={h, alt})
        return self._fetcher

    def capabilities(self) -> Capabilities:
        predictive = self.mode == "predictive"
        return Capabilities(keyword_search=True, filters=frozenset(), max_page_size=10 if predictive else 250,
                            pagination="none" if predictive else "page", product_detail=True, variants=True, offers=True,
                            reviews=True, requires_credentials=False, structured_attributes=False, freshness="live")

    def configured_status(self) -> ConnectorStatus:
        return _STATUS.get(self.retailer.status, ConnectorStatus.DISABLED)

    # ------------------------------------------------------------------ http
    def _url(self, path: str) -> str:
        base = self.retailer.base_url.rstrip("/")
        return base + path

    def _get_json(self, url: str, deadline: float | None, *, missing: ConnectorErrorKind = ConnectorErrorKind.NOT_SUPPORTED):
        try:
            resp = self.fetcher.get(url, deadline=deadline)
        except httpx.TimeoutException as exc:
            raise ConnectorError(ConnectorErrorKind.TIMEOUT, f"{type(exc).__name__} for {urlparse(url).path}") from exc
        except HostCoolingDown as exc:
            raise ConnectorError(ConnectorErrorKind.RATE_LIMITED, str(exc), retry_after=exc.seconds) from exc
        except httpx.TransportError as exc:
            if type(exc).__name__ == "BlockedDestination":
                raise ConnectorError(ConnectorErrorKind.BLOCKED, str(exc)) from exc
            raise ConnectorError(ConnectorErrorKind.UNAVAILABLE, f"{type(exc).__name__}") from exc
        if resp.status_code == 429:
            raise ConnectorError(ConnectorErrorKind.RATE_LIMITED, "HTTP 429", retry_after=retry_after_seconds(resp))
        if resp.status_code in (401, 403):
            raise ConnectorError(ConnectorErrorKind.BLOCKED, f"HTTP {resp.status_code} (password-protected or blocked)")
        if resp.status_code == 404:
            raise ConnectorError(missing, f"HTTP 404 for {urlparse(url).path}")
        if resp.status_code >= 500:
            raise ConnectorError(ConnectorErrorKind.UNAVAILABLE, f"HTTP {resp.status_code}")
        if resp.status_code != 200:
            raise ConnectorError(ConnectorErrorKind.MALFORMED, f"unexpected HTTP {resp.status_code}")
        try:
            return resp.json()
        except ValueError as exc:
            raise ConnectorError(ConnectorErrorKind.MALFORMED, "response is not JSON") from exc

    # ------------------------------------------------------------------ search
    def search(self, request: SearchRequest, *, deadline: float | None = None) -> SearchPage:
        if not request.keywords.strip():
            return SearchPage(listings=[])
        if self.mode == "catalogue":
            return self._catalogue_search(request, deadline)
        params = {"q": request.keywords[:200], "resources[type]": "product",
                  "resources[limit]": str(max(1, min(10, request.page_size))),
                  "resources[options][unavailable_products]": "last"}
        data = self._get_json(self._url("/search/suggest.json?" + urlencode(params)), deadline)
        try:
            products = data["resources"]["results"]["products"]
            if not isinstance(products, list):
                raise TypeError
        except (KeyError, TypeError) as exc:
            raise ConnectorError(ConnectorErrorKind.MALFORMED, "no resources.results.products in predictive search response") from exc
        listings, skipped = [], 0
        for p in products:
            try:
                listings.append(self._from_predictive(p))
            except (KeyError, TypeError, ValueError):
                skipped += 1
        issues = [FetchIssue(FetchIssueKind.MALFORMED_PAGE, f"{skipped} malformed products skipped")] if skipped else []
        return SearchPage(listings=listings, has_more=False, issues=issues, skipped_malformed=skipped)

    def _from_predictive(self, p: dict) -> RawListing:
        if not p.get("id") or not p.get("title"):
            raise ValueError("product without id/title")
        path = urlparse(p.get("url") or f"/products/{p['handle']}").path
        image = p.get("image") or (p.get("featured_image") or {}).get("url")
        return RawListing(
            source_product_id=str(p["id"]), title=str(p["title"])[:500], url=self._url(path), brand=p.get("vendor") or None,
            description=html_to_text(p.get("body")), images=[image] if image else [],
            price_min=_money(p.get("price_min") or p.get("price")), price_max=_money(p.get("price_max") or p.get("price")),
            currency=self.retailer.currency,
            availability=ParsedAvailability.IN_STOCK if p.get("available") is True else
            ParsedAvailability.OUT_OF_STOCK if p.get("available") is False else ParsedAvailability.UNKNOWN,
            retailer_category=p.get("type") or None, tags=_tags(p.get("tags"))[:40],
            raw={"handle": p.get("handle"), "compare_at_price_max": p.get("compare_at_price_max"), "endpoint": "search/suggest.json"},
        )

    def _catalogue_search(self, request: SearchRequest, deadline) -> SearchPage:
        data = self._get_json(self._url(f"/products.json?limit=250&page={request.page}"), deadline)
        products = data.get("products") if isinstance(data, dict) else None
        if not isinstance(products, list):
            raise ConnectorError(ConnectorErrorKind.MALFORMED, "no products array in /products.json")
        terms = [t for t in re.findall(r"[a-z0-9]+", request.keywords.lower()) if len(t) > 1]
        out, skipped = [], 0
        for p in products:
            try:
                hay = " ".join([p.get("title", ""), p.get("product_type", ""), " ".join(_tags(p.get("tags")))]).lower()
                if terms and sum(t in hay for t in terms) < max(1, (len(terms) + 1) // 2):
                    continue
                out.append(self._from_products_json(p))
            except (KeyError, TypeError, ValueError):
                skipped += 1
        return SearchPage(listings=out, has_more=len(products) == 250, skipped_malformed=skipped)

    def _from_products_json(self, p: dict) -> RawListing:
        option_names = [o.get("name") for o in p.get("options") or [] if isinstance(o, dict)]
        variants = []
        for v in p.get("variants") or []:
            opts = {name: v.get(f"option{i + 1}") for i, name in enumerate(option_names) if name and v.get(f"option{i + 1}")}
            variants.append(RawVariant(str(v["id"]), title=v.get("title"), options=opts, price=_money(v.get("price")),
                                       currency=self.retailer.currency, sku=v.get("sku") or None, gtin=v.get("barcode") or None,
                                       availability=ParsedAvailability.IN_STOCK if v.get("available") is True else
                                       ParsedAvailability.OUT_OF_STOCK if v.get("available") is False else ParsedAvailability.UNKNOWN))
        prices = [v.price for v in variants if v.price is not None]
        return RawListing(
            source_product_id=str(p["id"]), title=p["title"][:500], url=self._url(f"/products/{p['handle']}"),
            brand=p.get("vendor") or None, description=html_to_text(p.get("body_html")),
            images=[i.get("src") for i in (p.get("images") or [])[:6] if isinstance(i, dict) and i.get("src")],
            price_min=min(prices) if prices else None, price_max=max(prices) if prices else None, currency=self.retailer.currency,
            availability=_listing_availability(variants), retailer_category=p.get("product_type") or None,
            tags=_tags(p.get("tags"))[:40], variants=variants, spec_table=spec_rows_from_html(p.get("body_html")),
            detail_fetched=True, raw={"handle": p.get("handle"), "endpoint": "products.json"},
        )

    # ------------------------------------------------------------------ detail
    def get_product(self, ref: RawListing, *, deadline: float | None = None) -> RawListing:
        handle = (ref.raw or {}).get("handle") or urlparse(ref.url).path.rstrip("/").split("/products/")[-1]
        if not handle or "/" in handle:
            raise ConnectorError(ConnectorErrorKind.MALFORMED, f"can't derive product handle from {ref.url}")
        p = self._get_json(self._url(f"/products/{quote(handle)}.js"), deadline, missing=ConnectorErrorKind.NOT_FOUND)
        if not isinstance(p, dict) or "variants" not in p:
            raise ConnectorError(ConnectorErrorKind.MALFORMED, "product .js without variants")
        names = []
        for o in p.get("options") or []:
            names.append(o.get("name") if isinstance(o, dict) else str(o))
        variants = []
        for v in p.get("variants") or []:
            try:
                opts = {}
                values = v.get("options") or [v.get("option1"), v.get("option2"), v.get("option3")]
                for name, value in zip(names, values):
                    if name and value and name.lower() != "title":
                        opts[name] = str(value)
                variants.append(RawVariant(
                    str(v["id"]), title=v.get("title"), options=opts, price=_cents(v.get("price")), currency=self.retailer.currency,
                    availability=ParsedAvailability.IN_STOCK if v.get("available") is True else
                    ParsedAvailability.OUT_OF_STOCK if v.get("available") is False else ParsedAvailability.UNKNOWN,
                    sku=v.get("sku") or None, gtin=v.get("barcode") or None,
                ))
            except (KeyError, TypeError):
                continue
        prices = [v.price for v in variants if v.price is not None]
        images = [("https:" + i if isinstance(i, str) and i.startswith("//") else i) for i in (p.get("images") or [])[:6] if isinstance(i, str)]
        description_html = p.get("description")
        return RawListing(
            source_product_id=str(p.get("id") or ref.source_product_id), title=str(p.get("title") or ref.title)[:500], url=ref.url,
            brand=p.get("vendor") or ref.brand, description=html_to_text(description_html) or ref.description,
            images=images or ref.images, price_min=min(prices) if prices else ref.price_min,
            price_max=max(prices) if prices else ref.price_max, currency=self.retailer.currency,
            availability=_listing_availability(variants) if variants else ref.availability,
            retailer_category=p.get("type") or ref.retailer_category, tags=_tags(p.get("tags"))[:40] or ref.tags,
            variants=variants, spec_table=spec_rows_from_html(description_html), detail_fetched=True,
            raw={**(ref.raw or {}), "handle": handle, "detail_endpoint": "products/{handle}.js"},
        )

    def get_offers(self, ref: RawListing, *, deadline: float | None = None) -> list[RawVariant]:
        return self.get_product(ref, deadline=deadline).variants

    def get_reviews(self, ref: RawListing, *, deadline: float | None = None, limit: int = 50) -> list[RawReview]:
        """schema.org Review objects the store publishes in the product page's
        JSON-LD (present only when the store's review app emits them). Returns
        [] when the page has none: absence of markup is not 'no reviews'."""
        path = urlparse(ref.url).path
        if "/products/" not in path:
            raise ConnectorError(ConnectorErrorKind.MALFORMED, f"not a product URL: {ref.url}")
        try:
            resp = self.fetcher.get(self._url(path), deadline=deadline, headers={"Accept": "text/html"})
        except HostCoolingDown as exc:
            raise ConnectorError(ConnectorErrorKind.RATE_LIMITED, str(exc), retry_after=exc.seconds) from exc
        except httpx.TimeoutException as exc:
            raise ConnectorError(ConnectorErrorKind.TIMEOUT, type(exc).__name__) from exc
        except httpx.TransportError as exc:
            raise ConnectorError(ConnectorErrorKind.UNAVAILABLE, type(exc).__name__) from exc
        if resp.status_code == 429:
            raise ConnectorError(ConnectorErrorKind.RATE_LIMITED, "HTTP 429", retry_after=retry_after_seconds(resp))
        if resp.status_code == 404:
            raise ConnectorError(ConnectorErrorKind.NOT_FOUND, "product page 404")
        if resp.status_code != 200:
            raise ConnectorError(ConnectorErrorKind.UNAVAILABLE, f"HTTP {resp.status_code}")
        return reviews_from_jsonld(resp.text, page_url=self._url(path))[:limit]

    def health(self, *, deadline: float | None = None) -> ConnectorHealth:
        status = self.configured_status()
        if status is not ConnectorStatus.LIVE:
            return ConnectorHealth(status, "not enabled")
        import time
        t0 = time.monotonic()
        try:
            self.search(SearchRequest(keywords="a", page_size=1), deadline=deadline)
        except ConnectorError as exc:
            return ConnectorHealth(status, f"unhealthy: {exc}", latency_ms=(time.monotonic() - t0) * 1000)
        return ConnectorHealth(status, "ok", latency_ms=(time.monotonic() - t0) * 1000)


def reviews_from_jsonld(page_html: str, *, page_url: str) -> list[RawReview]:
    import hashlib
    import json
    from datetime import datetime

    soup = BeautifulSoup(page_html, "lxml")
    nodes = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                if "@graph" in node:
                    stack.extend(node["@graph"] if isinstance(node["@graph"], list) else [node["@graph"]])
                if node.get("@type") in ("Product", ["Product"]) or "review" in node:
                    rv = node.get("review")
                    nodes.extend(rv if isinstance(rv, list) else [rv] if rv else [])
            elif isinstance(node, list):
                stack.extend(node)
    out = []
    for r in nodes:
        if not isinstance(r, dict):
            continue
        body = r.get("reviewBody") or r.get("description")
        if not body or not isinstance(body, str):
            continue
        author = r.get("author")
        author = author.get("name") if isinstance(author, dict) else author if isinstance(author, str) else None
        rating = None
        rr = r.get("reviewRating")
        if isinstance(rr, dict) and rr.get("ratingValue") is not None:
            try:
                best = float(rr.get("bestRating") or 5)
                rating = round(float(rr["ratingValue"]) / best * 5, 2) if best else None
            except (TypeError, ValueError):
                rating = None
        published = None
        if isinstance(r.get("datePublished"), str):
            try:
                published = datetime.fromisoformat(r["datePublished"].replace("Z", "+00:00")).replace(tzinfo=None)
            except ValueError:
                published = None
        rid = hashlib.sha256(f"{author}|{r.get('datePublished')}|{body}".encode()).hexdigest()[:40]
        out.append(RawReview(source_review_id=rid, body=html_to_text(body) or body, rating=rating, title=r.get("name"),
                             author=author, verified_purchase=None, reviewed_at=published, url=page_url))
    return out


def _listing_availability(variants: list[RawVariant]) -> ParsedAvailability:
    if any(v.availability is ParsedAvailability.IN_STOCK for v in variants):
        return ParsedAvailability.IN_STOCK
    if variants and all(v.availability is ParsedAvailability.OUT_OF_STOCK for v in variants):
        return ParsedAvailability.OUT_OF_STOCK
    return ParsedAvailability.UNKNOWN
