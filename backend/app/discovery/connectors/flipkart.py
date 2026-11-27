"""
Flipkart Affiliate API connector (credentials required).

Built from Flipkart's published Affiliate API 1.0 documentation
(https://affiliate.flipkart.com/api-docs/): keyword search at
  GET https://affiliate-api.flipkart.net/affiliate/1.0/search.json?query=..&resultCount=N
with headers Fk-Affiliate-Id / Fk-Affiliate-Token, returning `products[]`
entries with productBaseInfoV1 (title, prices, inStock, productUrl, brand,
attributes) and categorySpecificInfoV1 (keySpecs, detailedSpecs,
specificationList).

STATUS: implemented against the documentation and tested only with
fixtures modelled on it. It has NOT been verified against the live API
(no affiliate credentials available). Until FLIPKART_AFFILIATE_ID and
FLIPKART_AFFILIATE_TOKEN (names configurable in the retailer policy) are
set, configured_status() is AWAITING_CREDENTIALS and the orchestrator never
calls it. Field names should be re-checked against a real response before
the retailer is marked live.

No scraping fallback exists, by design: Flipkart's terms don't permit
automated access to its website.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode, urlparse

import httpx

from app.discovery.connectors.base import (
    Capabilities, ConnectorError, ConnectorErrorKind, ConnectorStatus, RawListing, RetailerConnector, SearchPage, SearchRequest,
)
from app.discovery.connectors.registry import register
from app.parsers.base import FetchIssue, FetchIssueKind, ParsedAvailability
from app.parsers.http import HostCoolingDown, HttpFetcher, retry_after_seconds

API_HOST = "affiliate-api.flipkart.net"
SEARCH_URL = f"https://{API_HOST}/affiliate/1.0/search.json"
DEFAULT_CREDENTIALS = {"id": "FLIPKART_AFFILIATE_ID", "token": "FLIPKART_AFFILIATE_TOKEN"}


def _amount(block) -> tuple[Decimal | None, str | None]:
    if not isinstance(block, dict) or block.get("amount") in (None, ""):
        return None, None
    try:
        return Decimal(str(block["amount"])), (block.get("currency") or "INR")
    except InvalidOperation:
        return None, None


@register
class FlipkartAffiliateConnector(RetailerConnector):
    type_key = "flipkart_affiliate"

    def _creds(self) -> tuple[str | None, str | None]:
        names = {**DEFAULT_CREDENTIALS, **(self.retailer.policy.get("credentials") or {})}
        import os
        return os.environ.get(names["id"]), os.environ.get(names["token"])

    def capabilities(self) -> Capabilities:
        return Capabilities(keyword_search=True, filters=frozenset(), max_page_size=10, pagination="none",
                            product_detail=False, variants=False, offers=False, reviews=False,
                            requires_credentials=True, structured_attributes=True, freshness="live")

    def configured_status(self) -> ConnectorStatus:
        if self.retailer.status in (ConnectorStatus.DISABLED.value, ConnectorStatus.BLOCKED_BY_POLICY.value):
            return ConnectorStatus(self.retailer.status)
        aff_id, token = self._creds()
        if not aff_id or not token:
            return ConnectorStatus.AWAITING_CREDENTIALS
        return ConnectorStatus.LIVE if self.retailer.status == ConnectorStatus.LIVE.value else ConnectorStatus.DISABLED

    @property
    def fetcher(self) -> HttpFetcher:
        if self._fetcher is None:
            aff_id, token = self._creds()
            self._fetcher = HttpFetcher(timeout=self.timeout, allowed_hosts={API_HOST},
                                        headers={"Fk-Affiliate-Id": aff_id or "", "Fk-Affiliate-Token": token or "",
                                                 "User-Agent": self.user_agent, "Accept": "application/json"})
        return self._fetcher

    def search(self, request: SearchRequest, *, deadline: float | None = None) -> SearchPage:
        if self.configured_status() is ConnectorStatus.AWAITING_CREDENTIALS:
            raise ConnectorError(ConnectorErrorKind.AUTH, "Flipkart affiliate credentials are not configured")
        url = SEARCH_URL + "?" + urlencode({"query": request.keywords[:200], "resultCount": max(1, min(10, request.page_size))})
        try:
            resp = self.fetcher.get(url, deadline=deadline)
        except httpx.TimeoutException as exc:
            raise ConnectorError(ConnectorErrorKind.TIMEOUT, type(exc).__name__) from exc
        except HostCoolingDown as exc:
            raise ConnectorError(ConnectorErrorKind.RATE_LIMITED, str(exc), retry_after=exc.seconds) from exc
        except httpx.TransportError as exc:
            raise ConnectorError(ConnectorErrorKind.UNAVAILABLE, type(exc).__name__) from exc
        if resp.status_code in (401, 403):
            raise ConnectorError(ConnectorErrorKind.AUTH, f"HTTP {resp.status_code}: credentials rejected")
        if resp.status_code == 429:
            raise ConnectorError(ConnectorErrorKind.RATE_LIMITED, "HTTP 429", retry_after=retry_after_seconds(resp))
        if resp.status_code >= 500:
            raise ConnectorError(ConnectorErrorKind.UNAVAILABLE, f"HTTP {resp.status_code}")
        if resp.status_code != 200:
            raise ConnectorError(ConnectorErrorKind.MALFORMED, f"unexpected HTTP {resp.status_code}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise ConnectorError(ConnectorErrorKind.MALFORMED, "response is not JSON") from exc
        products = data.get("products") if isinstance(data, dict) else None
        if not isinstance(products, list):
            raise ConnectorError(ConnectorErrorKind.MALFORMED, "no products array")
        listings, skipped = [], 0
        for p in products:
            try:
                listings.append(self._parse(p))
            except (KeyError, TypeError, ValueError):
                skipped += 1
        issues = [FetchIssue(FetchIssueKind.MALFORMED_PAGE, f"{skipped} malformed products skipped")] if skipped else []
        return SearchPage(listings=listings, has_more=False, issues=issues, skipped_malformed=skipped)

    def _parse(self, p: dict) -> RawListing:
        base = p["productBaseInfoV1"]
        if not base.get("productId") or not base.get("title"):
            raise ValueError("missing productId/title")
        special, cur1 = _amount(base.get("flipkartSpecialPrice"))
        selling, cur2 = _amount(base.get("flipkartSellingPrice"))
        price, currency = (special, cur1) if special is not None else (selling, cur2)
        url = base.get("productUrl") or ""
        if urlparse(url).scheme not in ("http", "https"):
            raise ValueError("bad productUrl")
        in_stock = base.get("inStock")
        spec_info = p.get("categorySpecificInfoV1") or {}
        spec_table: dict[str, str] = {}
        for group in spec_info.get("specificationList") or []:
            for row in (group or {}).get("values") or []:
                key, value = row.get("key"), row.get("value")
                if key and value:
                    spec_table.setdefault(str(key), ", ".join(map(str, value)) if isinstance(value, list) else str(value))
        attrs = {k: v for k, v in (base.get("attributes") or {}).items() if v not in (None, "")}
        images = list((base.get("imageUrls") or {}).values())[:4]
        return RawListing(
            source_product_id=str(base["productId"]), title=str(base["title"])[:500], url=url, brand=base.get("productBrand") or None,
            description=base.get("productDescription") or None, images=[i for i in images if isinstance(i, str)],
            price_min=price, price_max=price, currency=currency,
            availability=ParsedAvailability.IN_STOCK if in_stock is True else ParsedAvailability.OUT_OF_STOCK if in_stock is False else ParsedAvailability.UNKNOWN,
            retailer_category=base.get("categoryPath") or None, structured=attrs, spec_table=spec_table,
            identifiers={}, detail_fetched=bool(spec_table),
            raw={"keySpecs": spec_info.get("keySpecs"), "mrp": str(_amount(base.get("maximumRetailPrice"))[0] or "")},
        )
