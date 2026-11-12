"""
Shopify is the "one cooperative storefront format" ShopDeck starts with
(per the V1 roadmap: prove the connector architecture on one reliable
platform before adding more).

Almost every Shopify store publicly exposes a stable, undocumented-but-
widely-relied-upon JSON feed at /products.json — no HTML scraping, no
anti-bot fighting, just a paginated JSON API. That makes it the right
first connector: reliable data, low breakage risk, fast to parse.
"""
from __future__ import annotations

from urllib.parse import urljoin, urlparse

import httpx

from app.parsers.base import (
    StoreConnector, NormalizedProduct, NormalizedVariant, ParsedAvailability,
    ConnectionCheckResult, StoreUnavailable, FetchResult, FetchIssue, FetchIssueKind,
)
from app.parsers.http import HttpFetcher
from app.parsers.identity import extract_identity

PRODUCTS_PER_PAGE = 250  # Shopify's max page size for this endpoint


class ShopifyConnector(StoreConnector):
    def _base_url(self) -> str:
        parsed = urlparse(self.store_url)
        return f"{parsed.scheme}://{parsed.netloc}"

    def _client(self) -> HttpFetcher:
        # SSRF guard, per-host rate limit/concurrency and transient-error retries: see parsers/http.py
        return HttpFetcher(timeout=self.timeout, headers={"User-Agent": self.user_agent, "Accept": "application/json"})

    def check(self) -> ConnectionCheckResult:
        base = self._base_url()
        try:
            with self._client() as client:
                resp = client.get(urljoin(base, "/products.json"), params={"limit": 1})
                if resp.status_code != 200:
                    return ConnectionCheckResult(ok=False, detail=f"products.json returned {resp.status_code}")
                data = resp.json()
                if "products" not in data:
                    return ConnectionCheckResult(ok=False, detail="Not a recognizable Shopify catalogue")

                store_name = urlparse(base).netloc
                identity = {"favicon": None, "banner": None, "accent": None}
                try:
                    meta = client.get(base)
                    if meta.status_code == 200:
                        title_match = _extract_title(meta.text)
                        if title_match:
                            store_name = title_match
                        identity = extract_identity(meta.text, base, urlparse(base).netloc)
                except httpx.HTTPError:
                    pass  # non-fatal — we already confirmed the catalogue works

                return ConnectionCheckResult(
                    ok=True, store_name=store_name,
                    logo_url=identity["favicon"], banner_url=identity["banner"], accent_color=identity["accent"],
                )
        except (httpx.HTTPError, ValueError) as exc:
            return ConnectionCheckResult(ok=False, detail=str(exc))

    def fetch_products(self, *, limit: int) -> FetchResult:
        """
        Completeness rule: the fetch is complete only if we observed the end
        of the feed (an empty page, or a short page we consumed entirely).
        Any failure on page >= 2, an unexpected payload, or hitting `limit`
        first yields complete=False. Shopify returns 200 + an empty list past
        the last page, so a non-200 on a later page is a failure, not the end.
        A failure on page 1 means nothing was fetched: StoreUnavailable.
        """
        base = self._base_url()
        url = urljoin(base, "/products.json")
        results: list[NormalizedProduct] = []
        errors: list[FetchIssue] = []
        skipped = 0
        pages_fetched = 0
        reached_end = False
        page = 1
        # Backstop against a server that ignores `page` and repeats itself.
        max_pages = limit // PRODUCTS_PER_PAGE + 5

        with self._client() as client:
            while True:
                if page > max_pages:
                    errors.append(FetchIssue(FetchIssueKind.LIMIT_REACHED, f"stopped after {max_pages} pages without reaching the end", url))
                    break
                try:
                    resp = client.get(url, params={"limit": PRODUCTS_PER_PAGE, "page": page})
                except httpx.HTTPError as exc:
                    if page == 1:
                        raise StoreUnavailable(str(exc)) from exc
                    errors.append(FetchIssue(FetchIssueKind.HTTP_ERROR, f"page {page}: {exc}", url))
                    break

                if resp.status_code != 200:
                    if page == 1:
                        raise StoreUnavailable(f"products.json returned {resp.status_code}")
                    kind = FetchIssueKind.RATE_LIMITED if resp.status_code == 429 else FetchIssueKind.BAD_STATUS
                    errors.append(FetchIssue(kind, f"page {page} returned {resp.status_code}", url))
                    break

                try:
                    raw_products = resp.json()["products"]
                    if not isinstance(raw_products, list):
                        raise TypeError("'products' is not a list")
                except (ValueError, KeyError, TypeError) as exc:
                    if page == 1:
                        raise StoreUnavailable(f"products.json returned an unrecognizable payload: {exc}") from exc
                    errors.append(FetchIssue(FetchIssueKind.MALFORMED_PAGE, f"page {page}: {exc}", url))
                    break

                pages_fetched += 1
                if not raw_products:
                    reached_end = True
                    break

                consumed_all = True
                for raw in raw_products:
                    if len(results) >= limit:
                        consumed_all = False
                        break
                    product = _safe_normalize(raw, base)
                    if product is None:
                        skipped += 1
                    else:
                        results.append(product)

                if consumed_all and len(raw_products) < PRODUCTS_PER_PAGE:
                    reached_end = True
                    break
                if len(results) >= limit:
                    errors.append(FetchIssue(
                        FetchIssueKind.LIMIT_REACHED,
                        f"reached max_products_per_store={limit} before the end of the feed", url,
                    ))
                    break
                page += 1

        complete = reached_end and not errors
        return FetchResult(
            products=results,
            complete=complete,
            errors=errors,
            pages_fetched=pages_fetched,
            skipped_malformed=skipped,
            checkpoint=None if complete else {"next_page": page},
        )


def _safe_normalize(raw: dict, base_url: str) -> NormalizedProduct | None:
    """Never let one malformed product take down the whole parse."""
    try:
        return _normalize(raw, base_url)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _normalize(raw: dict, base_url: str) -> NormalizedProduct:
    handle = raw.get("handle") or str(raw["id"])
    product_url = urljoin(base_url, f"/products/{handle}")

    images = [img.get("src") for img in raw.get("images", []) if img.get("src")]

    variants_raw = raw.get("variants", [])
    if not isinstance(variants_raw, list):
        variants_raw = []
    variants: list[NormalizedVariant] = []
    any_in_stock = False
    lowest_price = None

    for v in variants_raw:
        available = bool(v.get("available"))
        any_in_stock = any_in_stock or available
        try:
            price = float(v["price"]) if v.get("price") is not None else None
        except (TypeError, ValueError):
            price = None
        if price is not None and (lowest_price is None or price < lowest_price):
            lowest_price = price

        label_parts = [p for p in [v.get("option1"), v.get("option2"), v.get("option3")] if p and p != "Default Title"]
        title = v.get("title")
        fallback_label = title if title and title != "Default Title" else "Default"
        variants.append(NormalizedVariant(
            label=" / ".join(label_parts) or fallback_label,
            size=v.get("option1") if v.get("option1") != "Default Title" else None,
            color=v.get("option2"),
            price=price,
            availability=ParsedAvailability.IN_STOCK if available else ParsedAvailability.OUT_OF_STOCK,
            source_variant_id=str(v.get("id")) if v.get("id") is not None else None,
        ))

    availability = ParsedAvailability.UNKNOWN
    if variants:
        availability = ParsedAvailability.IN_STOCK if any_in_stock else ParsedAvailability.OUT_OF_STOCK

    return NormalizedProduct(
        source_id=str(raw["id"]),
        name=raw.get("title", "Untitled product").strip(),
        price=lowest_price,
        currency=None,  # Shopify's public JSON feed doesn't include currency; set at store level if known
        images=images,
        product_url=product_url,
        availability=availability,
        description=_strip_html(raw.get("body_html")),
        brand=raw.get("vendor"),
        tags=[t.strip() for t in raw.get("tags", []) if isinstance(t, str) and t.strip()] if isinstance(raw.get("tags"), list) else _split_tag_string(raw.get("tags")),
        variants=variants,
        raw_attributes={"product_type": raw.get("product_type")},
    )


def _split_tag_string(tags) -> list[str]:
    if isinstance(tags, str):
        return [t.strip() for t in tags.split(",") if t.strip()]
    return []


def _strip_html(html: str | None) -> str | None:
    if not html:
        return None
    from bs4 import BeautifulSoup
    text = BeautifulSoup(html, "lxml").get_text(separator=" ", strip=True)
    return text[:5000] or None  # guard against pathological description sizes


def _extract_title(html: str) -> str | None:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "lxml")
    if soup.title and soup.title.string:
        return soup.title.string.strip()[:255]
    return None
