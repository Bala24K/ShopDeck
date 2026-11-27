"""
Amazon India: configuration-required placeholder. Not implemented.

The legitimate route is Amazon's Creators API, which replaced Product
Advertising API 5.0 (Amazon: "PA-API 5 has been deprecated and is being
replaced by the Creators API"; calls to the old API return 403). Access is
tied to an approved Amazon Associates account; third-party sources report a
recent-sales requirement that could not be confirmed from Amazon's docs.

This connector deliberately does nothing: there are no credentials to test
with, and the Creators API request format was not available to build
against, so any implementation would be guesswork presented as a feature.
Amazon's Conditions of Use prohibit robots and data-extraction tools, so
there is no scraping fallback.

To implement: obtain Creators API access, write search() against the
documented request/response format, record fixtures from real responses,
then add opt-in live tests (tests/test_discovery_live.py) before setting the
retailer live.
"""
from __future__ import annotations

from app.discovery.connectors.base import (
    Capabilities, ConnectorError, ConnectorErrorKind, ConnectorStatus, RetailerConnector, SearchPage, SearchRequest,
)
from app.discovery.connectors.registry import register

STATUS_DETAIL = "Amazon Creators API integration not implemented: needs an approved Associates account and API access"


@register
class AmazonCreatorsConnector(RetailerConnector):
    type_key = "amazon_creators"

    def capabilities(self) -> Capabilities:
        return Capabilities(keyword_search=False, max_page_size=0, pagination="none", requires_credentials=True)

    def configured_status(self) -> ConnectorStatus:
        if self.retailer.status == ConnectorStatus.DISABLED.value:
            return ConnectorStatus.DISABLED
        return ConnectorStatus.AWAITING_CREDENTIALS

    def search(self, request: SearchRequest, *, deadline: float | None = None) -> SearchPage:
        raise ConnectorError(ConnectorErrorKind.NOT_SUPPORTED, STATUS_DETAIL)
