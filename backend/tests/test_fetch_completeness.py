"""
FetchResult contract: every way a connector can stop early must produce
complete=False with an explanatory issue; only an observed end-of-catalogue
is complete. Pure unit tests (HTTP mocked with respx, no database).
"""
import httpx
import pytest
import respx

from app.parsers import github_connector, shopify_connector
from app.parsers.base import FetchIssueKind, FetchResult, NormalizedProduct, StoreUnavailable
from app.parsers.github_connector import GitHubConnector
from app.parsers.jsonld_connector import JsonLdConnector
from app.parsers.shopify_connector import ShopifyConnector

SHOP = "https://shop.example"
PRODUCTS_URL = f"{SHOP}/products.json"


def shopify_product(pid, title=None, price="10.00"):
    return {
        "id": pid, "handle": f"p-{pid}", "title": title or f"Product {pid}", "vendor": "Acme",
        "tags": ["a"], "images": [], "variants": [{"id": pid * 10, "price": price, "available": True, "title": "Default Title"}],
    }


def paged(pages: dict[int, object]):
    """respx side effect serving `pages[page]`; values may be a list of products,
    an int status code, or an exception instance."""
    def handler(request):
        page = int(request.url.params.get("page", "1"))
        value = pages.get(page, [])
        if isinstance(value, Exception):
            raise value
        if isinstance(value, int):
            return httpx.Response(value, json={"errors": "nope"})
        return httpx.Response(200, json={"products": value})
    return handler


@pytest.fixture
def small_pages(monkeypatch):
    monkeypatch.setattr(shopify_connector, "PRODUCTS_PER_PAGE", 2)
    monkeypatch.setattr(github_connector, "PER_PAGE", 2)


def test_fetch_result_cannot_be_complete_with_errors():
    from app.parsers.base import FetchIssue
    with pytest.raises(ValueError):
        FetchResult(products=[], complete=True, errors=[FetchIssue(FetchIssueKind.BAD_STATUS, "x")])


# ---------------------------------------------------------------- Shopify

@respx.mock
def test_shopify_complete_when_end_of_feed_observed(small_pages):
    respx.get(PRODUCTS_URL).mock(side_effect=paged({1: [shopify_product(1), shopify_product(2)], 2: [shopify_product(3)]}))
    result = ShopifyConnector(SHOP).fetch_products(limit=100)
    assert result.complete and not result.errors
    assert [p.source_id for p in result.products] == ["1", "2", "3"]
    assert result.pages_fetched == 2


@respx.mock
def test_shopify_empty_catalogue_is_complete_and_distinguishable(small_pages):
    respx.get(PRODUCTS_URL).mock(side_effect=paged({1: []}))
    result = ShopifyConnector(SHOP).fetch_products(limit=100)
    assert result.complete is True and result.products == []


@pytest.mark.parametrize("failure, kind", [
    (500, FetchIssueKind.BAD_STATUS),
    (404, FetchIssueKind.BAD_STATUS),            # used to be read as "end of catalogue"
    (429, FetchIssueKind.RATE_LIMITED),
    (httpx.ConnectError("reset"), FetchIssueKind.HTTP_ERROR),
])
@respx.mock
def test_shopify_failure_on_later_page_is_incomplete_and_keeps_fetched(small_pages, failure, kind):
    respx.get(PRODUCTS_URL).mock(side_effect=paged({1: [shopify_product(1), shopify_product(2)], 2: failure}))
    result = ShopifyConnector(SHOP).fetch_products(limit=100)
    assert result.complete is False
    assert [e.kind for e in result.errors] == [kind]
    assert [p.source_id for p in result.products] == ["1", "2"]   # preserved for diagnostics / safe upsert
    assert result.checkpoint == {"next_page": 2}


@respx.mock
def test_shopify_malformed_later_page_is_incomplete(small_pages):
    def handler(request):
        if request.url.params["page"] == "1":
            return httpx.Response(200, json={"products": [shopify_product(1), shopify_product(2)]})
        return httpx.Response(200, text="<html>maintenance</html>")
    respx.get(PRODUCTS_URL).mock(side_effect=handler)
    result = ShopifyConnector(SHOP).fetch_products(limit=100)
    assert result.complete is False and result.errors[0].kind == FetchIssueKind.MALFORMED_PAGE


@respx.mock
def test_shopify_hitting_product_limit_is_incomplete(small_pages):
    respx.get(PRODUCTS_URL).mock(side_effect=paged({1: [shopify_product(1), shopify_product(2)], 2: [shopify_product(3), shopify_product(4)]}))
    result = ShopifyConnector(SHOP).fetch_products(limit=3)
    assert len(result.products) == 3
    assert result.complete is False and result.errors[0].kind == FetchIssueKind.LIMIT_REACHED


@respx.mock
def test_shopify_first_page_failure_is_store_unavailable(small_pages):
    respx.get(PRODUCTS_URL).mock(side_effect=paged({1: 503}))
    with pytest.raises(StoreUnavailable):
        ShopifyConnector(SHOP).fetch_products(limit=100)


# ---------------------------------------------------------------- GitHub

def repo(rid):
    return {"id": rid, "name": f"r{rid}", "full_name": f"acme/r{rid}", "html_url": f"https://github.com/acme/r{rid}",
            "owner": {"login": "acme", "avatar_url": "https://avatars.example/a"}, "topics": []}


def mock_github(pages: dict[int, object]):
    respx.get("https://api.github.com/users/acme").mock(return_value=httpx.Response(200, json={"type": "Organization"}))

    def handler(request):
        value = pages.get(int(request.url.params["page"]), [])
        if isinstance(value, httpx.Response):
            return value
        return httpx.Response(200, json=value)
    respx.get("https://api.github.com/orgs/acme/repos").mock(side_effect=handler)


RATE_LIMITED = httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, json={"message": "API rate limit exceeded"})


@respx.mock
def test_github_complete_listing(small_pages):
    mock_github({1: [repo(1), repo(2)], 2: [repo(3)]})
    result = GitHubConnector("https://github.com/acme").fetch_products(limit=100)
    assert result.complete and len(result.products) == 3


@respx.mock
def test_github_rate_limit_mid_pagination_is_incomplete_not_success(small_pages):
    mock_github({1: [repo(1), repo(2)], 2: RATE_LIMITED})
    result = GitHubConnector("https://github.com/acme").fetch_products(limit=100)
    assert result.complete is False
    assert result.errors[0].kind == FetchIssueKind.RATE_LIMITED
    assert [p.source_id for p in result.products] == ["1", "2"]


@respx.mock
def test_github_rate_limit_on_first_page_is_store_unavailable(small_pages):
    mock_github({1: RATE_LIMITED})
    with pytest.raises(StoreUnavailable, match="rate limit"):
        GitHubConnector("https://github.com/acme").fetch_products(limit=100)


@respx.mock
def test_github_transport_error_mid_pagination_keeps_fetched_repos(small_pages):
    respx.get("https://api.github.com/users/acme").mock(return_value=httpx.Response(200, json={"type": "Organization"}))

    def handler(request):
        if request.url.params["page"] == "1":
            return httpx.Response(200, json=[repo(1), repo(2)])
        raise httpx.ReadTimeout("slow")
    respx.get("https://api.github.com/orgs/acme/repos").mock(side_effect=handler)
    result = GitHubConnector("https://github.com/acme").fetch_products(limit=100)
    assert result.complete is False and result.errors[0].kind == FetchIssueKind.HTTP_ERROR
    assert len(result.products) == 2


# ---------------------------------------------------------------- JSON-LD

def product_page(sku, name):
    return (f'<html><head><script type="application/ld+json">{{"@type":"Product","sku":"{sku}","name":"{name}",'
            f'"offers":{{"price":"5","priceCurrency":"USD","availability":"https://schema.org/InStock"}}}}</script></head></html>')


HOME = '<html><head><title>Shop</title></head><body><a href="/products/a">a</a><a href="/products/b">b</a><a href="/products/c">c</a></body></html>'


def mock_jsonld(c_response):
    # A bare-host respx pattern matches every path, so pin the start page to "/".
    respx.route(method="GET", host="shop.example", path="/").mock(return_value=httpx.Response(200, text=HOME))
    respx.get(f"{SHOP}/products/a").mock(return_value=httpx.Response(200, text=product_page("A", "Alpha")))
    respx.get(f"{SHOP}/products/b").mock(return_value=httpx.Response(200, text=product_page("B", "Beta")))
    route = respx.get(f"{SHOP}/products/c")
    if isinstance(c_response, Exception):
        route.mock(side_effect=c_response)
    else:
        route.mock(return_value=c_response)


@respx.mock
def test_jsonld_full_crawl_is_complete():
    mock_jsonld(httpx.Response(200, text=product_page("C", "Gamma")))
    result = JsonLdConnector(SHOP).fetch_products(limit=100)
    assert result.complete and {p.source_id for p in result.products} == {"A", "B", "C"}


@pytest.mark.parametrize("c_response, kind", [
    (httpx.Response(503), FetchIssueKind.PAGE_FAILED),
    (httpx.Response(429), FetchIssueKind.RATE_LIMITED),
    (httpx.ConnectTimeout("t"), FetchIssueKind.PAGE_FAILED),
])
@respx.mock
def test_jsonld_failed_page_makes_crawl_incomplete(c_response, kind):
    mock_jsonld(c_response)
    result = JsonLdConnector(SHOP).fetch_products(limit=100)
    assert result.complete is False
    assert [e.kind for e in result.errors] == [kind]
    assert {p.source_id for p in result.products} == {"A", "B"}


@respx.mock
def test_jsonld_404_page_is_a_delisting_not_a_failure():
    mock_jsonld(httpx.Response(404))
    result = JsonLdConnector(SHOP).fetch_products(limit=100)
    assert result.complete is True
    assert result.stats["pages_missing"] == 1


@respx.mock
def test_jsonld_limit_with_unvisited_pages_is_incomplete():
    mock_jsonld(httpx.Response(200, text=product_page("C", "Gamma")))
    result = JsonLdConnector(SHOP).fetch_products(limit=1)
    assert len(result.products) == 1
    assert result.complete is False and result.errors[0].kind == FetchIssueKind.LIMIT_REACHED
