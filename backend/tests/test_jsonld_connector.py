from pathlib import Path

from bs4 import BeautifulSoup

from app.parsers.base import ParsedAvailability
from app.parsers.jsonld_connector import _extract_products_from_html, _find_product_links

FIXTURES = Path(__file__).parent / "fixtures"


def _load_soup():
    html = (FIXTURES / "jsonld_product.html").read_text()
    return BeautifulSoup(html, "lxml")


def test_extracts_product_from_jsonld_script():
    products = _extract_products_from_html(_load_soup())
    assert len(products) == 1

    product = products[0]
    assert product.name == "Hand-thrown Stoneware Mug"
    assert product.source_id == "MUG-STN-014"
    assert product.price == 34.00
    assert product.currency == "USD"
    assert product.availability == ParsedAvailability.IN_STOCK
    assert product.brand == "Wildflower Ceramics"
    assert len(product.images) == 2


def test_finds_same_domain_product_links():
    links = _find_product_links(_load_soup(), "https://wildflower-ceramics.example/")
    assert "https://wildflower-ceramics.example/products/mug-014" in links
    assert "https://wildflower-ceramics.example/products/vase-021" in links
    # /about isn't a product-shaped link, shouldn't be picked up
    assert not any("/about" in link for link in links)
