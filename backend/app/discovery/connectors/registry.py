"""
Connector type registry. A retailer row names its `connector_type`; this
maps it to a class. Test-only connectors are registered by tests, never
here, so they can't be configured in a real deployment.
"""
from __future__ import annotations

from app.discovery.connectors.base import RetailerConfig, RetailerConnector

_TYPES: dict[str, type[RetailerConnector]] = {}


def register(cls: type[RetailerConnector]) -> type[RetailerConnector]:
    _TYPES[cls.type_key] = cls
    return cls


def unregister(type_key: str) -> None:
    _TYPES.pop(type_key, None)


def connector_types() -> dict[str, type[RetailerConnector]]:
    _load_builtin()
    return dict(_TYPES)


def build(retailer: RetailerConfig, **kwargs) -> RetailerConnector:
    _load_builtin()
    try:
        cls = _TYPES[retailer.connector_type]
    except KeyError:
        raise ValueError(f"unknown connector type {retailer.connector_type!r}") from None
    return cls(retailer, **kwargs)


_loaded = False
_load_lock = __import__("threading").Lock()


def _load_builtin() -> None:
    """Import the built-in connector modules once. Locked, and the flag is
    set only after the imports finish: concurrent first searches otherwise
    saw `_loaded` before registration completed (found by
    bench/discovery_bench.py: "unknown connector type 'shopify'")."""
    global _loaded
    if _loaded:
        return
    with _load_lock:
        if _loaded:
            return
        import importlib
        for module in BUILTIN:  # imported for their @register side effect
            importlib.import_module(module)
        _loaded = True


BUILTIN: tuple[str, ...] = (
    "app.discovery.connectors.shopify",
    "app.discovery.connectors.flipkart",
    "app.discovery.connectors.amazon",
)
