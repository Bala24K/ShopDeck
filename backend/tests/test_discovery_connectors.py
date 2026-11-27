"""
Retailer connectors with mocked HTTP (respx): valid, empty, malformed,
missing fields, 429, 5xx, timeouts, retries, redirects, credentials; and the
robots.txt access gate. Shopify fixtures follow the shape of real
storefront responses (predictive search: prices as decimal strings, no
variants; product .js: prices in minor units, options + variants).
Flipkart fixtures follow the Affiliate API 1.0 documentation and are NOT a
substitute for a live check.
"""
from decimal import Decimal

import httpx
import pytest
import respx

from app.discovery.access import check_access, parse_robots
from app.discovery.connectors import registry
from app.discovery.connectors.base import ConnectorError, ConnectorErrorKind, ConnectorStatus, RetailerConfig, SearchRequest
from app.discovery.extraction import extract_listing
from app.parsers.base import ParsedAvailability

BASE = "https://tees.example"


def shop(status="live", **policy):
    return registry.build(RetailerConfig(id="r1", key="shopify:tees.example", name="Tees", connector_type="shopify",
                                         base_url=BASE, currency="INR", policy=policy, status=status), timeout=3)


PREDICTIVE = {"resources": {"results": {"products": [
    {"available": True, "body": "<p>Made from <strong>100% combed cotton</strong>, 240 GSM.</p>", "handle": "oversized-tee",
     "id": 101, "image": "https://cdn.example/1.jpg", "price": "699.00", "price_max": "699.00", "price_min": "699.00",
     "tags": "['oversized', 'tees']", "title": "Oversized T-Shirt", "type": "Men Oversized T-Shirt",
     "url": "/products/oversized-tee?_pos=1&_psq=oversized", "variants": [], "vendor": "Tees Co"},
    {"available": False, "handle": "relaxed-tee", "id": 102, "title": "Relaxed Tee", "price": "1,299.00",
     "url": "/products/relaxed-tee", "vendor": "Tees Co"},
    {"title": "no id: skipped"},
]}}}

PRODUCT_JS = {
    "id": 101, "title": "Oversized T-Shirt", "handle": "oversized-tee", "vendor": "Tees Co", "type": "Men Oversized T-Shirt",
    "tags": ["oversized"], "price": 69900, "available": True,
    "options": [{"name": "Color", "position": 1, "values": ["Black"]}, {"name": "Size", "position": 2, "values": ["M", "L"]}],
    "description": "<p>Crafted from 100% combed cotton.</p><table><tr><th>Fabric weight</th><td>240 GSM</td></tr>"
                   "<tr><th>Fit</th><td>Oversized</td></tr></table><ul><li>Care: Machine wash cold</li></ul>",
    "images": ["//cdn.example/a.jpg"],
    "variants": [
        {"id": 1, "title": "Black / M", "option1": "Black", "option2": "M", "options": ["Black", "M"], "price": 69900, "available": True, "sku": "T-M"},
        {"id": 2, "title": "Black / L", "option1": "Black", "option2": "L", "options": ["Black", "L"], "price": 74900, "available": False, "sku": "T-L"},
    ],
}


@respx.mock
def test_shopify_predictive_search_parses_listings():
    respx.get(url__startswith=f"{BASE}/search/suggest.json").mock(return_value=httpx.Response(200, json=PREDICTIVE))
    page = shop().search(SearchRequest(keywords="oversized cotton t-shirt", page_size=10))
    assert [l.source_product_id for l in page.listings] == ["101", "102"]
    a, b = page.listings
    assert a.url == f"{BASE}/products/oversized-tee" and a.price_min == Decimal("699.00") and a.currency == "INR"
    assert a.availability is ParsedAvailability.IN_STOCK and b.availability is ParsedAvailability.OUT_OF_STOCK
    assert b.price_min == Decimal("1299.00") and a.tags == ["oversized", "tees"] and "combed cotton" in a.description
    assert page.skipped_malformed == 1 and page.issues and not page.has_more


@respx.mock
def test_shopify_search_sends_bounded_predictive_parameters():
    route = respx.get(url__startswith=f"{BASE}/search/suggest.json").mock(return_value=httpx.Response(200, json=PREDICTIVE))
    shop().search(SearchRequest(keywords="tee", page_size=50))
    q = route.calls.last.request.url.params
    assert q["resources[limit]"] == "10" and q["resources[type]"] == "product" and q["q"] == "tee"


@respx.mock
def test_shopify_empty_results():
    respx.get(url__startswith=f"{BASE}/search/suggest.json").mock(
        return_value=httpx.Response(200, json={"resources": {"results": {"products": []}}}))
    assert shop().search(SearchRequest(keywords="nothing")).listings == []


@pytest.mark.parametrize("response, kind", [
    (httpx.Response(200, json={"unexpected": True}), ConnectorErrorKind.MALFORMED),
    (httpx.Response(200, text="<html>not json</html>"), ConnectorErrorKind.MALFORMED),
    (httpx.Response(429, headers={"retry-after": "120"}), ConnectorErrorKind.RATE_LIMITED),
    (httpx.Response(503), ConnectorErrorKind.UNAVAILABLE),
    (httpx.Response(403), ConnectorErrorKind.BLOCKED),
    (httpx.Response(404), ConnectorErrorKind.NOT_SUPPORTED),
])
@respx.mock
def test_shopify_error_responses_map_to_connector_errors(response, kind):
    respx.get(url__startswith=f"{BASE}/search/suggest.json").mock(return_value=response)
    with pytest.raises(ConnectorError) as exc:
        shop().search(SearchRequest(keywords="tee"))
    assert exc.value.kind is kind


@respx.mock
def test_shopify_timeout_is_reported_as_timeout():
    respx.get(url__startswith=f"{BASE}/search/suggest.json").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ConnectorError) as exc:
        shop().search(SearchRequest(keywords="tee"))
    assert exc.value.kind is ConnectorErrorKind.TIMEOUT


@respx.mock
def test_shopify_transient_failure_is_retried():
    route = respx.get(url__startswith=f"{BASE}/search/suggest.json").mock(
        side_effect=[httpx.Response(503), httpx.Response(200, json=PREDICTIVE)])
    c = shop()
    assert len(c.search(SearchRequest(keywords="tee")).listings) == 2
    assert route.call_count == 2 and c.fetcher.retries == 1


@respx.mock
def test_shopify_redirect_to_another_host_is_blocked():
    respx.get(url__startswith=f"{BASE}/search/suggest.json").mock(
        return_value=httpx.Response(302, headers={"location": "https://elsewhere.example/x"}))
    with pytest.raises(ConnectorError) as exc:
        shop().search(SearchRequest(keywords="tee"))
    assert exc.value.kind is ConnectorErrorKind.BLOCKED


@respx.mock
def test_shopify_product_detail_gives_variants_and_spec_rows_that_extraction_uses():
    respx.get(url__startswith=f"{BASE}/search/suggest.json").mock(return_value=httpx.Response(200, json=PREDICTIVE))
    respx.get(f"{BASE}/products/oversized-tee.js").mock(return_value=httpx.Response(200, json=PRODUCT_JS))
    c = shop()
    listing = c.search(SearchRequest(keywords="tee")).listings[0]
    detail = c.get_product(listing)
    assert detail.detail_fetched and len(detail.variants) == 2
    m, l = detail.variants
    assert m.options == {"Color": "Black", "Size": "M"} and m.price == Decimal("699.00") and l.price == Decimal("749.00")
    assert l.availability is ParsedAvailability.OUT_OF_STOCK and detail.availability is ParsedAvailability.IN_STOCK
    assert detail.spec_table["Fabric weight"] == "240 GSM" and detail.images == ["https://cdn.example/a.jpg"]
    ex = extract_listing(detail, "apparel.tops.tshirt")
    assert ex.attrs["size"]["v"] == ["L", "M"] and ex.attrs["size"]["m"] == "structured"
    assert ex.attrs["gsm"]["v"] == 240.0 and ex.attrs["gsm"]["m"] == "spec_table"
    assert ex.attrs["fit"]["m"] == "spec_table" and ex.attrs["composition"]["v"] == {"cotton": 100.0}
    assert ex.variant_axes["1"] == {"colour": "black", "size": "M"}


@respx.mock
def test_shopify_catalogue_mode_filters_locally_and_paginates():
    products = [{"id": i, "title": f"Oversized Tee {i}" if i % 2 else f"Jeans {i}", "handle": f"p{i}", "product_type": "",
                 "options": [{"name": "Size"}], "variants": [{"id": i * 10, "option1": "M", "price": "999.00", "available": True}]}
                for i in range(250)]
    respx.get(f"{BASE}/products.json?limit=250&page=1").mock(return_value=httpx.Response(200, json={"products": products}))
    page = shop(search_mode="catalogue").search(SearchRequest(keywords="oversized tee", page=1))
    assert len(page.listings) == 125 and page.has_more
    assert all("Tee" in l.title for l in page.listings) and page.listings[0].variants[0].options == {"Size": "M"}


def test_shopify_status_follows_the_retailer_row():
    assert shop().configured_status() is ConnectorStatus.LIVE
    assert shop(status="blocked_by_policy").configured_status() is ConnectorStatus.BLOCKED_BY_POLICY


# ---------------------------------------------------------------- Flipkart (documentation-shaped fixtures)

def flipkart(**policy):
    return registry.build(RetailerConfig(id="f", key="flipkart", name="Flipkart", connector_type="flipkart_affiliate",
                                         base_url="https://www.flipkart.com", policy=policy, status="live"), timeout=3)


FK = {"products": [{
    "productBaseInfoV1": {
        "productId": "COMGZ123", "title": "ASUS TUF Gaming F15 (Core i7, 16 GB/512 GB SSD, RTX 4060)",
        "productDescription": "Gaming laptop", "imageUrls": {"200x200": "https://img.example/a.jpg"},
        "maximumRetailPrice": {"amount": 104990, "currency": "INR"}, "flipkartSellingPrice": {"amount": 89990, "currency": "INR"},
        "flipkartSpecialPrice": {"amount": 84990, "currency": "INR"}, "productUrl": "https://dl.flipkart.com/dl/x",
        "productBrand": "ASUS", "inStock": True, "categoryPath": "Computers>Laptops", "attributes": {"color": "Black"},
    },
    "categorySpecificInfoV1": {"keySpecs": ["16 GB RAM"], "specificationList": [
        {"key": "Memory", "values": [{"key": "RAM", "value": ["16 GB"]}, {"key": "SSD Capacity", "value": ["512 GB"]}]},
        {"key": "Graphics", "values": [{"key": "Graphic Processor", "value": ["NVIDIA GeForce RTX 4060"]}]},
    ]},
}, {"productBaseInfoV1": {"title": "missing id"}}]}


def test_flipkart_awaits_credentials_without_them(monkeypatch):
    monkeypatch.delenv("FLIPKART_AFFILIATE_ID", raising=False)
    monkeypatch.delenv("FLIPKART_AFFILIATE_TOKEN", raising=False)
    c = flipkart()
    assert c.configured_status() is ConnectorStatus.AWAITING_CREDENTIALS
    with pytest.raises(ConnectorError) as exc:
        c.search(SearchRequest(keywords="laptop"))
    assert exc.value.kind is ConnectorErrorKind.AUTH


@respx.mock
def test_flipkart_parses_documented_shape_with_spec_table(monkeypatch):
    monkeypatch.setenv("FLIPKART_AFFILIATE_ID", "aff")
    monkeypatch.setenv("FLIPKART_AFFILIATE_TOKEN", "tok")
    route = respx.get(url__startswith="https://affiliate-api.flipkart.net/affiliate/1.0/search.json").mock(
        return_value=httpx.Response(200, json=FK))
    page = flipkart().search(SearchRequest(keywords="rtx 4060 laptop", page_size=10))
    req = route.calls.last.request
    assert req.headers["Fk-Affiliate-Id"] == "aff" and req.url.params["resultCount"] == "10"
    (l,) = page.listings
    assert page.skipped_malformed == 1
    assert l.price_min == Decimal("84990") and l.currency == "INR" and l.spec_table["RAM"] == "16 GB"
    ex = extract_listing(l, "electronics.computers.laptop")
    assert ex.attrs["ram_gb"]["v"] == 16.0 and ex.attrs["ram_gb"]["m"] == "spec_table"
    assert ex.attrs["storage_gb"]["v"] == 512.0 and ex.attrs["gpu_model"]["v"] == "rtx_4060"


@respx.mock
def test_flipkart_rejected_credentials(monkeypatch):
    monkeypatch.setenv("FLIPKART_AFFILIATE_ID", "aff")
    monkeypatch.setenv("FLIPKART_AFFILIATE_TOKEN", "bad")
    respx.get(url__startswith="https://affiliate-api.flipkart.net/").mock(return_value=httpx.Response(401))
    with pytest.raises(ConnectorError) as exc:
        flipkart().search(SearchRequest(keywords="laptop"))
    assert exc.value.kind is ConnectorErrorKind.AUTH


def test_amazon_is_a_configuration_required_placeholder():
    c = registry.build(RetailerConfig(id="a", key="amazon-in", name="Amazon", connector_type="amazon_creators",
                                      base_url="https://www.amazon.in", status="live"))
    assert c.configured_status() is ConnectorStatus.AWAITING_CREDENTIALS and not c.capabilities().keyword_search
    with pytest.raises(ConnectorError) as exc:
        c.search(SearchRequest(keywords="laptop"))
    assert exc.value.kind is ConnectorErrorKind.NOT_SUPPORTED


# ---------------------------------------------------------------- robots.txt gate

ROBOTS = """
User-agent: *
Disallow: /admin
Disallow: /search
Allow: /search/suggest.json$
Disallow: /*.atom
Disallow: /collections/*sort_by*

User-agent: otherbot
Disallow: /
"""


def test_robots_matching_follows_rfc9309():
    rules = parse_robots(ROBOTS)
    assert rules.allowed("/products/x.js")[0]
    assert not rules.allowed("/search?q=x")[0]
    assert rules.allowed("/search/suggest.json")[0]                     # longer Allow beats Disallow
    assert not rules.allowed("/search/suggest.json?q=x")[0]             # $ anchors: the query string breaks it
    assert not rules.allowed("/blogs/news.atom")[0]                     # wildcard
    assert not rules.allowed("/collections/all?sort_by=price")[0]
    assert not parse_robots(ROBOTS, agent="otherbot").allowed("/products/x.js")[0]
    assert parse_robots("User-agent: *\nDisallow:\n").allowed("/anything")[0]


@respx.mock
def test_access_check_records_blocking_rules():
    respx.get(f"{BASE}/robots.txt").mock(return_value=httpx.Response(200, text=ROBOTS))
    record = check_access(BASE, ["/search/suggest.json?q=t", "/products/x.js"])
    assert record["allowed"] is False and record["paths"]["/search/suggest.json?q=t"]["rule"] == "Disallow: /search"
    assert record["terms_review"].startswith("required")


@respx.mock
def test_access_check_404_means_no_restrictions_but_5xx_means_unknown():
    respx.get(f"{BASE}/robots.txt").mock(return_value=httpx.Response(404))
    assert check_access(BASE, ["/x"])["allowed"] is True
    respx.get(f"{BASE}/robots.txt").mock(return_value=httpx.Response(503))
    assert check_access(BASE, ["/x"])["allowed"] is False


@pytest.mark.db
def test_admin_adds_a_store_live_only_when_access_is_allowed():
    from app.database.session import SessionLocal
    from app.discovery.admin import add_shopify
    from app.discovery.search import ensure_categories

    allow = lambda base, paths: {"allowed": True, "paths": {p: {"allowed": True, "rule": None} for p in paths}}
    deny = lambda base, paths: {"allowed": False, "paths": {p: {"allowed": False, "rule": "Disallow: /search"} for p in paths}}
    with SessionLocal() as db:
        ensure_categories(db)
        ok = add_shopify(db, "https://good.example", name="Good", categories=["apparel"], access_checker=allow)
        bad = add_shopify(db, "https://bad.example", name="Bad", categories=["apparel"], access_checker=deny)
        assert ok.status == "live" and ok.key == "shopify:good.example"
        assert bad.status == "blocked_by_policy" and "Disallow: /search" in bad.status_detail
        with pytest.raises(ValueError):
            add_shopify(db, "http://insecure.example", name="x", categories=[], access_checker=allow)
        with pytest.raises(ValueError):
            add_shopify(db, "https://x.example", name="x", categories=["not.a.category"], access_checker=allow)
