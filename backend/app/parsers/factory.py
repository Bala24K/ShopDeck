"""
Single place that decides which StoreConnector handles a given URL.
Nothing else in the app should instantiate a connector directly — this
keeps adding a new store platform to a one-file change (write the
connector, register it here).
"""
from app.models.store import ConnectorType
from app.parsers.base import StoreConnector
from app.parsers.shopify_connector import ShopifyConnector
from app.parsers.jsonld_connector import JsonLdConnector
from app.parsers.github_connector import GitHubConnector

# Tried in order; first one whose .check() succeeds wins.
CANDIDATES: list[tuple[ConnectorType, type[StoreConnector]]] = [
    (ConnectorType.SHOPIFY_JSON, ShopifyConnector),
    (ConnectorType.JSONLD, JsonLdConnector),
    (ConnectorType.GITHUB, GitHubConnector),
]

# github.com is never going to be a Shopify or JSON-LD storefront — skip
# straight to the right connector instead of burning two wasted requests
# (and, more importantly, GitHub API rate-limit quota) per domain check.
_DOMAIN_SHORTCUTS: dict[str, ConnectorType] = {
    "github.com": ConnectorType.GITHUB,
}


def build_connector(connector_type: ConnectorType, store_url: str, *, timeout: float, user_agent: str) -> StoreConnector:
    for candidate_type, cls in CANDIDATES:
        if candidate_type == connector_type:
            return cls(store_url, timeout=timeout, user_agent=user_agent)
    raise ValueError(f"Unknown connector type: {connector_type}")


def detect_connector(store_url: str, *, timeout: float, user_agent: str):
    """
    Try each known connector's cheap `.check()` in order and return the
    first one that works, along with its check result. Returns
    (None, None) if nothing recognizes this store.
    """
    from urllib.parse import urlparse
    domain = urlparse(store_url).netloc.lower().removeprefix("www.")

    shortcut = _DOMAIN_SHORTCUTS.get(domain)
    if shortcut:
        cls = dict(CANDIDATES)[shortcut]
        result = cls(store_url, timeout=timeout, user_agent=user_agent).check()
        if result.ok:
            return shortcut, result
        return None, None

    for connector_type, cls in CANDIDATES:
        connector = cls(store_url, timeout=timeout, user_agent=user_agent)
        result = connector.check()
        if result.ok:
            return connector_type, result
    return None, None
