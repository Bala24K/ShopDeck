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
    ConnectionCheckResult, StoreUnavailable,
)
from app.parsers.identity import extract_identity

PRODUCTS_PER_PAGE = 250  # Shopify's max page size for this endpoint


class ShopifyConnector(StoreConnector):
    def _base_url(self) -> str:
        parsed = urlparse(self.store_url)
        return f"{parsed.scheme}://{parsed.netloc}"

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.timeout,
            headers={"User-Agent": self.user_agent, "Accept": "application/json"},
            follow_redirects=True,
        )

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

    def fetch_products(self, *, limit: int) -> list[NormalizedProduct]:
        base = self._base_url()
        results: list[NormalizedProduct] = []
        page = 1

        try:
            with self._client() as client:
                while len(results) < limit:
                    resp = client.get(
                        urljoin(base, "/products.json"),
                        params={"limit": PRODUCTS_PER_PAGE, "page": page},
                    )
                    if resp.status_code != 200:
                        if page == 1:
                            raise StoreUnavailable(f"products.json returned {resp.status_code}")
                        break  # later pages 404'ing just means we've reached the end

                    payload = resp.json()
                    raw_products = payload.get("products", [])
                    if not raw_products:
                        break

                    for raw in raw_products:
                        product = _safe_normalize(raw, base)
                        if product is not None:
                            results.append(product)
                        if len(results) >= limit:
                            break

                    if len(raw_products) < PRODUCTS_PER_PAGE:
                        break
                    page += 1
        except httpx.HTTPError as exc:
            if not results:
                raise StoreUnavailable(str(exc)) from exc
            # We got partway through — return what we have; the caller
            # records this refresh as PARTIAL rather than FAILED.

        return results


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
