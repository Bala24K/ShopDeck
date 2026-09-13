"""
Fallback connector for stores that aren't Shopify. Many storefronts
(WooCommerce, custom builds, and most that care at all about Google
Shopping) embed schema.org Product data as JSON-LD <script> blocks on
product pages. That's a standard, not a platform, so this connector
works across a wide long tail — at the cost of being less reliable than
a platform-specific API.

V1 strategy: fetch the given URL, pull any Product JSON-LD found there,
then follow same-domain links that look like product pages (heuristics:
"/product/", "/products/", "/shop/", "/item/") up to a page budget, and
extract JSON-LD from each. This is deliberately simple — no JS
rendering, no sitemap crawling yet — good enough to prove the connector
contract on a second store type.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from app.parsers.base import (
    StoreConnector, NormalizedProduct, NormalizedVariant, ParsedAvailability,
    ConnectionCheckResult, StoreUnavailable,
)
from app.parsers.identity import extract_identity

PRODUCT_LINK_PATTERN = re.compile(r"/(product|products|shop|item)/", re.IGNORECASE)
MAX_PAGES_TO_CRAWL = 300


class JsonLdConnector(StoreConnector):
    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.timeout,
            headers={"User-Agent": self.user_agent, "Accept": "text/html"},
            follow_redirects=True,
        )

    def check(self) -> ConnectionCheckResult:
        try:
            with self._client() as client:
                resp = client.get(self.store_url)
                if resp.status_code != 200:
                    return ConnectionCheckResult(ok=False, detail=f"Store returned {resp.status_code}")
                soup = BeautifulSoup(resp.text, "lxml")
                products = _extract_products_from_html(soup)
                title = soup.title.string.strip()[:255] if soup.title and soup.title.string else urlparse(self.store_url).netloc
                if not products and not _find_product_links(soup, self.store_url):
                    return ConnectionCheckResult(
                        ok=False,
                        detail="No product data (schema.org JSON-LD) found on this page",
                    )
                identity = extract_identity(resp.text, self.store_url, urlparse(self.store_url).netloc)
                return ConnectionCheckResult(
                    ok=True, store_name=title,
                    logo_url=identity["favicon"], banner_url=identity["banner"], accent_color=identity["accent"],
                )
        except httpx.HTTPError as exc:
            return ConnectionCheckResult(ok=False, detail=str(exc))

    def fetch_products(self, *, limit: int) -> list[NormalizedProduct]:
        try:
            with self._client() as client:
                resp = client.get(self.store_url)
                if resp.status_code != 200:
                    raise StoreUnavailable(f"Store returned {resp.status_code}")
                soup = BeautifulSoup(resp.text, "lxml")

                results: list[NormalizedProduct] = list(_extract_products_from_html(soup))
                links = _find_product_links(soup, self.store_url)

                visited = {self.store_url}
                for link in links[:MAX_PAGES_TO_CRAWL]:
                    if len(results) >= limit or link in visited:
                        continue
                    visited.add(link)
                    try:
                        page = client.get(link)
                        if page.status_code != 200:
                            continue
                        page_soup = BeautifulSoup(page.text, "lxml")
                        results.extend(_extract_products_from_html(page_soup))
                    except httpx.HTTPError:
                        continue  # one bad page never aborts the crawl

                return results[:limit]
        except httpx.HTTPError as exc:
            raise StoreUnavailable(str(exc)) from exc


def _find_product_links(soup: BeautifulSoup, base_url: str) -> list[str]:
    domain = urlparse(base_url).netloc
    links = []
    seen = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if not PRODUCT_LINK_PATTERN.search(href):
            continue
        full = urljoin(base_url, href)
        if urlparse(full).netloc != domain:
            continue
        if full not in seen:
            seen.add(full)
            links.append(full)
    return links


def _extract_products_from_html(soup: BeautifulSoup) -> list[NormalizedProduct]:
    products = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        for entry in _flatten_jsonld(data):
            product = _safe_normalize_jsonld(entry)
            if product:
                products.append(product)
    return products


def _flatten_jsonld(data):
    if isinstance(data, list):
        for item in data:
            yield from _flatten_jsonld(item)
    elif isinstance(data, dict):
        if data.get("@type") == "Product":
            yield data
        elif "@graph" in data:
            yield from _flatten_jsonld(data["@graph"])


def _safe_normalize_jsonld(entry: dict) -> NormalizedProduct | None:
    try:
        return _normalize_jsonld(entry)
    except (KeyError, TypeError, ValueError):
        return None


def _normalize_jsonld(entry: dict) -> NormalizedProduct:
    name = entry.get("name", "Untitled product").strip()
    source_id = str(entry.get("sku") or entry.get("productID") or name)

    images = entry.get("image")
    if isinstance(images, str):
        images = [images]
    elif not isinstance(images, list):
        images = []

    offers = entry.get("offers")
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    elif not isinstance(offers, dict):
        offers = {}

    price = None
    try:
        if offers.get("price") is not None:
            price = float(offers["price"])
        elif offers.get("lowPrice") is not None:
            price = float(offers["lowPrice"])
    except (TypeError, ValueError):
        price = None

    availability_raw = str(offers.get("availability", "")).lower()
    if "instock" in availability_raw:
        availability = ParsedAvailability.IN_STOCK
    elif "outofstock" in availability_raw or "soldout" in availability_raw:
        availability = ParsedAvailability.OUT_OF_STOCK
    else:
        availability = ParsedAvailability.UNKNOWN

    product_url = offers.get("url") or entry.get("url") or ""

    brand = entry.get("brand")
    if isinstance(brand, dict):
        brand = brand.get("name")

    return NormalizedProduct(
        source_id=source_id,
        name=name,
        price=price,
        currency=offers.get("priceCurrency"),
        images=images,
        product_url=product_url,
        availability=availability,
        description=(entry.get("description") or "").strip()[:5000] or None,
        brand=brand if isinstance(brand, str) else None,
        tags=[],
        variants=[],
        raw_attributes=None,
    )
