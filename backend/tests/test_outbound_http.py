"""
Outbound HTTP layer: SSRF guard, retries with Retry-After, rate limiting,
and bounded concurrent JSON-LD crawling. Pure unit tests (respx, no DB).
"""
import threading
import time

import httpx
import pytest
import respx

from app.parsers import http as outbound
from app.parsers.base import FetchIssueKind
from app.parsers.http import BlockedDestination, HttpFetcher, check_destination
from app.parsers.jsonld_connector import JsonLdConnector
from app.parsers.shopify_connector import ShopifyConnector


@pytest.fixture
def guard_on(monkeypatch):
    monkeypatch.setattr(outbound.settings, "allow_private_network_fetch", False)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/products.json",
    "http://localhost:8000/",
    "http://10.1.2.3/",
    "http://192.168.0.10/",
    "http://172.16.5.5/",
    "http://169.254.169.254/latest/meta-data/",   # cloud metadata
    "http://[::1]/",
    "http://[fd00::1]/",
    "http://0.0.0.0/",
    "file:///etc/passwd",
])
def test_ssrf_guard_blocks_non_public_destinations(guard_on, url):
    with pytest.raises(BlockedDestination):
        check_destination(url)


def test_ssrf_guard_allows_public_ip(guard_on):
    check_destination("http://93.184.216.34/")  # literal public address: no DNS needed


@respx.mock
def test_ssrf_guard_applies_to_redirect_hops(guard_on):
    respx.get("http://93.184.216.34/start").mock(
        return_value=httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"}))
    meta = respx.get("http://169.254.169.254/latest/meta-data/").mock(return_value=httpx.Response(200, text="secret"))
    with HttpFetcher(timeout=5, headers={}) as fetcher, pytest.raises(BlockedDestination):
        fetcher.get("http://93.184.216.34/start")
    assert not meta.called


def test_add_store_check_reports_blocked_destination(guard_on):
    result = ShopifyConnector("http://169.254.169.254").check()
    assert result.ok is False and "non-public" in result.detail


@respx.mock
def test_transient_statuses_are_retried_then_succeed():
    route = respx.get("https://shop.example/x").mock(side_effect=[httpx.Response(503), httpx.Response(502), httpx.Response(200, text="ok")])
    sleeps = []
    with HttpFetcher(timeout=5, headers={}, max_retries=2, sleep=sleeps.append) as fetcher:
        assert fetcher.get("https://shop.example/x").status_code == 200
    assert route.call_count == 3 and len(sleeps) == 2


@respx.mock
def test_retry_after_is_honoured():
    respx.get("https://shop.example/x").mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200)])
    sleeps = []
    with HttpFetcher(timeout=5, headers={}, sleep=sleeps.append) as fetcher:
        assert fetcher.get("https://shop.example/x").status_code == 200
    assert sleeps and sleeps[0] >= 7


@respx.mock
def test_retry_after_longer_than_the_cap_is_reported_not_slept(monkeypatch):
    monkeypatch.setattr(outbound.settings, "http_retry_max_sleep_seconds", 30)
    route = respx.get("https://shop.example/x").mock(return_value=httpx.Response(429, headers={"Retry-After": "3600"}))
    sleeps = []
    with HttpFetcher(timeout=5, headers={}, sleep=sleeps.append) as fetcher:
        assert fetcher.get("https://shop.example/x").status_code == 429
    assert route.call_count == 1 and sleeps == []


@respx.mock
def test_non_transient_errors_are_not_retried():
    route = respx.get("https://shop.example/x").mock(return_value=httpx.Response(500))
    with HttpFetcher(timeout=5, headers={}, sleep=lambda s: None) as fetcher:
        assert fetcher.get("https://shop.example/x").status_code == 500
    assert route.call_count == 1


@respx.mock
def test_transport_errors_are_retried_then_raised():
    route = respx.get("https://shop.example/x").mock(side_effect=httpx.ConnectError("reset"))
    with HttpFetcher(timeout=5, headers={}, max_retries=2, sleep=lambda s: None) as fetcher, pytest.raises(httpx.ConnectError):
        fetcher.get("https://shop.example/x")
    assert route.call_count == 3


@respx.mock
def test_shopify_page_recovers_from_a_transient_429():
    pages = {"1": [httpx.Response(429, headers={"Retry-After": "0"}),
                   httpx.Response(200, json={"products": [{"id": 1, "title": "A", "variants": []}]})]}

    def handler(request):
        queue_ = pages.get(request.url.params["page"])
        return queue_.pop(0) if queue_ else httpx.Response(200, json={"products": []})
    respx.get("https://shop.example/products.json").mock(side_effect=handler)
    result = ShopifyConnector("https://shop.example").fetch_products(limit=100)
    assert result.complete and len(result.products) == 1


def test_token_bucket_limits_request_rate():
    budget = outbound._HostBudget(rate=50.0, burst=1, concurrency=4)
    start = time.monotonic()
    for _ in range(6):
        budget.acquire_token()
    elapsed = time.monotonic() - start
    assert elapsed >= 0.09  # 5 tokens beyond the burst at 50/s ≈ 0.1s


def test_jsonld_crawl_is_concurrent_but_bounded(monkeypatch):
    monkeypatch.setattr(outbound.settings, "jsonld_crawl_concurrency", 3)
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "jsonld_crawl_concurrency", 3)
    in_flight, peak, lock = 0, 0, threading.Lock()
    links = "".join(f'<a href="/products/p{i}">p</a>' for i in range(12))

    def page(request):
        nonlocal in_flight, peak
        with lock:
            in_flight += 1
            peak = max(peak, in_flight)
        time.sleep(0.05)
        with lock:
            in_flight -= 1
        sku = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, text=f'<script type="application/ld+json">{{"@type":"Product","sku":"{sku}","name":"{sku}"}}</script>')

    with respx.mock:
        respx.route(method="GET", host="shop.example", path="/").mock(return_value=httpx.Response(200, text=f"<html>{links}</html>"))
        respx.route(method="GET", host="shop.example", path__startswith="/products/").mock(side_effect=page)
        started = time.monotonic()
        result = JsonLdConnector("https://shop.example").fetch_products(limit=100)
        elapsed = time.monotonic() - started

    assert result.complete and [p.source_id for p in result.products] == [f"p{i}" for i in range(12)]  # link order kept
    assert 1 < peak <= 3
    assert elapsed < 12 * 0.05  # faster than sequential


def test_jsonld_stops_submitting_once_the_limit_is_met(monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "jsonld_crawl_concurrency", 2)
    links = "".join(f'<a href="/products/p{i}">p</a>' for i in range(20))
    with respx.mock:
        respx.route(method="GET", host="shop.example", path="/").mock(return_value=httpx.Response(200, text=f"<html>{links}</html>"))
        route = respx.route(method="GET", host="shop.example", path__startswith="/products/").mock(
            side_effect=lambda r: httpx.Response(200, text=f'<script type="application/ld+json">{{"@type":"Product","sku":"{r.url.path}","name":"x"}}</script>'))
        result = JsonLdConnector("https://shop.example").fetch_products(limit=4)
    assert len(result.products) == 4 and result.complete is False
    assert result.errors[0].kind == FetchIssueKind.LIMIT_REACHED
    assert route.call_count <= 6  # bounded: stopped well short of 20 pages


def test_detection_rejects_non_public_url_instead_of_misdetecting_it(guard_on):
    """Regression (found in the Docker integration check): the metadata URL was
    blocked by the SSRF guard for Shopify/JSON-LD, then accepted by the GitHub
    connector, which read the first path segment ('latest') as a username."""
    from app.parsers.factory import detect_connector

    assert detect_connector("http://169.254.169.254/latest/meta-data/", timeout=2, user_agent="t") == (None, None)


def test_github_connector_only_accepts_github_hosts():
    from app.parsers.github_connector import GitHubConnector

    result = GitHubConnector("https://shop.example/acme").check()
    assert result.ok is False and "github.com" in result.detail
