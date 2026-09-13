import json
from pathlib import Path

from app.parsers.base import ParsedAvailability
from app.parsers.shopify_connector import _normalize, _safe_normalize

FIXTURES = Path(__file__).parent / "fixtures"


def _load_fixture():
    return json.loads((FIXTURES / "shopify_products.json").read_text())["products"]


def test_normalize_picks_lowest_variant_price():
    raw = _load_fixture()[0]  # Eclipse Oversized Tee
    product = _normalize(raw, "https://example-store.myshopify.com")

    assert product.name == "Eclipse Oversized Tee"
    assert product.price == 1499.00  # lowest of 1499/1499/1599
    assert product.source_id == "1001"
    assert product.product_url == "https://example-store.myshopify.com/products/eclipse-oversized-tee"


def test_normalize_availability_true_if_any_variant_in_stock():
    raw = _load_fixture()[0]
    product = _normalize(raw, "https://example-store.myshopify.com")
    # 2 of 3 variants available -> whole product counts as in stock
    assert product.availability == ParsedAvailability.IN_STOCK


def test_normalize_availability_false_if_all_variants_out_of_stock():
    raw = _load_fixture()[1]  # Wanderer Denim Jacket, single unavailable variant
    product = _normalize(raw, "https://example-store.myshopify.com")
    assert product.availability == ParsedAvailability.OUT_OF_STOCK


def test_normalize_strips_html_from_description():
    raw = _load_fixture()[0]
    product = _normalize(raw, "https://example-store.myshopify.com")
    assert "<p>" not in product.description
    assert "<strong>" not in product.description
    assert "graphic print" in product.description


def test_normalize_handles_comma_string_tags():
    raw = _load_fixture()[1]  # tags is a comma string, not a list
    product = _normalize(raw, "https://example-store.myshopify.com")
    assert product.tags == ["denim", "jacket", "blue"]


def test_normalize_handles_list_tags():
    raw = _load_fixture()[0]
    product = _normalize(raw, "https://example-store.myshopify.com")
    assert product.tags == ["oversized", "graphic", "black", "streetwear"]


def test_variant_labels_omit_default_title():
    raw = _load_fixture()[1]
    product = _normalize(raw, "https://example-store.myshopify.com")
    assert product.variants[0].label == "Default"


def test_malformed_variants_field_degrades_gracefully_not_crash():
    """This is the 'one broken product must never crash the parse' rule,
    applied at the product level: a product with a garbage `variants`
    field should still be ingested (with no variants / no price) instead
    of raising and taking the rest of the store's parse down with it."""
    raw = _load_fixture()[2]  # "Malformed Product" - variants is a string, not a list
    product = _safe_normalize(raw, "https://example-store.myshopify.com")

    assert product is not None
    assert product.name == "Malformed Product"
    assert product.variants == []
    assert product.price is None
