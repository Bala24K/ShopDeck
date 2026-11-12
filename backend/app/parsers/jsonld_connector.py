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
    ConnectionCheckResult, StoreUnavailable, FetchResult, FetchIssue, FetchIssueKind,
)
from app.parsers.http import HttpFetcher
from app.parsers.identity import extract_identity

PRODUCT_LINK_PATTERN = re.compile(r"/(product|products|shop|item)/", re.IGNORECASE)
MAX_PAGES_TO_CRAWL = 300


class JsonLdConnector(StoreConnector):
    def _client(self) -> HttpFetcher:
        # SSRF guard, per-host rate limit/concurrency and transient-error retries: see parsers/http.py
        return HttpFetcher(timeout=self.timeout, headers={"User-Agent": self.user_agent, "Accept": "text/html"})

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

    def fetch_products(self, *, limit: int) -> FetchResult:
        """
        One bad page still never aborts the crawl, but it is no longer
        invisible: any product page that fails (transport error, 429, 5xx,
        other non-200) makes the result incomplete, because the products on
        it are unknown rather than gone. 404/410 is the exception — the
        store is telling us that page no longer exists, which is exactly a
        delisting — and is counted in stats instead. Running out of crawl
        budget or hitting `limit` with links left unvisited is also
        incomplete.

        Inherent limitation: "complete" means complete relative to the
        product links discoverable from the start page. A start page that
        only links a subset of the catalogue can still look complete; the
        refresh's shrink guard is the backstop for that.
        """
        try:
            with self._client() as client:
                resp = client.get(self.store_url)
                if resp.status_code != 200:
                    raise StoreUnavailable(f"Store returned {resp.status_code}")
                soup = BeautifulSoup(resp.text, "lxml")

                results: list[NormalizedProduct] = list(_extract_products_from_html(soup))
                links = _find_product_links(soup, self.store_url)
                errors: list[FetchIssue] = []
                pages_fetched = 1
                pages_missing = 0

                if len(links) > MAX_PAGES_TO_CRAWL:
                    errors.append(FetchIssue(
                        FetchIssueKind.LIMIT_REACHED,
                        f"{len(links) - MAX_PAGES_TO_CRAWL} product links beyond the {MAX_PAGES_TO_CRAWL}-page crawl budget were not visited",
                        self.store_url,
                    ))

                crawl = [link for link in links[:MAX_PAGES_TO_CRAWL] if link != self.store_url]
                outcomes, unvisited = _crawl_pages(client, crawl, limit=limit - len(results))
                # Merge in link order (not completion order) so results are deterministic.
                for link in crawl:
                    outcome = outcomes.get(link)
                    if outcome is None:
                        continue
                    kind, value = outcome
                    if kind == "products":
                        pages_fetched += 1
                        results.extend(value)
                    elif kind == "missing":
                        pages_missing += 1
                    else:
                        errors.append(value)
                if unvisited:
                    errors.append(FetchIssue(
                        FetchIssueKind.LIMIT_REACHED,
                        f"reached max_products_per_store={limit} with {unvisited} product pages unvisited",
                        self.store_url,
                    ))

                if len(results) > limit and not any(e.kind == FetchIssueKind.LIMIT_REACHED for e in errors):
                    errors.append(FetchIssue(
                        FetchIssueKind.LIMIT_REACHED,
                        f"found {len(results)} products, kept the first {limit}", self.store_url,
                    ))

                return FetchResult(
                    products=results[:limit],
                    complete=not errors,
                    errors=errors,
                    pages_fetched=pages_fetched,
                    stats={"product_links_found": len(links), "pages_missing": pages_missing},
                )
        except httpx.HTTPError as exc:
            # Only the start-page request can get here; product-page errors are caught above.
            raise StoreUnavailable(str(exc)) from exc


def _fetch_page(client, link: str):
    """Runs in a crawl worker thread: fetch + parse one product page."""
    try:
        page = client.get(link)
    except httpx.HTTPError as exc:
        return "error", FetchIssue(FetchIssueKind.PAGE_FAILED, str(exc), link)
    if page.status_code in (404, 410):
        return "missing", None
    if page.status_code != 200:
        kind = FetchIssueKind.RATE_LIMITED if page.status_code == 429 else FetchIssueKind.PAGE_FAILED
        return "error", FetchIssue(kind, f"returned {page.status_code}", link)
    return "products", _extract_products_from_html(BeautifulSoup(page.text, "lxml"))


def _crawl_pages(client, links: list[str], *, limit: int) -> tuple[dict, int]:
    """
    Bounded concurrent crawl. At most `jsonld_crawl_concurrency` requests are
    in flight (the shared HttpFetcher additionally enforces the per-host rate
    limit and concurrency cap), and submissions stop once enough products have
    been collected — so a slow parser/consumer naturally throttles fetching
    instead of an unbounded backlog of pages piling up in memory.
    Returns ({link: outcome}, number_of_links_not_visited).
    """
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    from app.config import get_settings

    workers = max(1, get_settings().jsonld_crawl_concurrency)
    outcomes: dict[str, tuple] = {}
    collected = 0
    pending = iter(links)
    submitted = 0
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="jsonld-crawl") as pool:
        in_flight: dict = {}
        while True:
            while len(in_flight) < workers and collected < limit:
                link = next(pending, None)
                if link is None:
                    break
                in_flight[pool.submit(_fetch_page, client, link)] = link
                submitted += 1
            if not in_flight:
                break
            done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
            for future in done:
                link = in_flight.pop(future)
                outcomes[link] = future.result()
                if outcomes[link][0] == "products":
                    collected += len(outcomes[link][1])
    return outcomes, len(links) - submitted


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
