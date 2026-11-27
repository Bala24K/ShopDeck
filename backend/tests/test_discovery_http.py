"""
HttpFetcher hardening used by retailer connectors: host allow-list (incl.
redirects), deadlines, and connect-time IP validation (DNS rebinding).
"""
import socket

import httpx
import pytest
import respx

from app.parsers import http as http_mod
from app.parsers.http import BlockedDestination, DeadlineExceeded, HttpFetcher, _ValidatingBackend


@pytest.fixture
def strict(monkeypatch):
    """Turn the SSRF guard on (the test env allows private fetches by default)."""
    monkeypatch.setattr(http_mod.settings, "allow_private_network_fetch", False)


def fake_dns(monkeypatch, answers):
    """answers: list of IPs returned by successive getaddrinfo calls."""
    calls = iter(answers)

    def getaddrinfo(host, port, *a, **kw):
        ip = next(calls)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


def test_validating_backend_refuses_private_addresses_at_connect_time(strict, monkeypatch):
    fake_dns(monkeypatch, ["127.0.0.1"])
    with pytest.raises(BlockedDestination):
        _ValidatingBackend().connect_tcp("rebind.example", 80)


def test_dns_rebinding_between_check_and_connect_is_blocked(strict, monkeypatch):
    """The request hook sees a public IP, the connection would resolve to
    loopback. The connect-time check catches it, so nothing is fetched."""
    fake_dns(monkeypatch, ["93.184.216.34", "127.0.0.1", "127.0.0.1"])
    fetcher = HttpFetcher(timeout=2, headers={}, max_retries=0)
    assert fetcher.pinned
    with pytest.raises(BlockedDestination):
        fetcher.get("http://rebind.example/")
    fetcher.close()


@respx.mock
def test_allowed_hosts_block_redirects_off_the_retailer():
    respx.get("https://shop.example/search").mock(return_value=httpx.Response(302, headers={"location": "https://evil.example/x"}))
    respx.get("https://evil.example/x").mock(return_value=httpx.Response(200, json={}))
    fetcher = HttpFetcher(timeout=2, headers={}, max_retries=0, allowed_hosts={"shop.example"})
    with pytest.raises(BlockedDestination, match="not an allowed host"):
        fetcher.get("https://shop.example/search")
    with pytest.raises(BlockedDestination):
        fetcher.get("https://evil.example/x")
    fetcher.close()


class FakeClock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_deadline_already_passed_raises_before_any_request():
    clock = FakeClock()
    fetcher = HttpFetcher(timeout=2, headers={}, clock=clock, sleep=clock.sleep)
    with pytest.raises(DeadlineExceeded):
        fetcher.get("https://shop.example/", deadline=clock.t - 1)
    fetcher.close()


@respx.mock
def test_retries_never_sleep_past_the_deadline(monkeypatch):
    monkeypatch.setattr(http_mod.settings, "http_retry_base_seconds", 1.0)
    route = respx.get("https://shop.example/s").mock(return_value=httpx.Response(503))
    clock = FakeClock()
    fetcher = HttpFetcher(timeout=5, headers={}, max_retries=5, clock=clock, sleep=clock.sleep)
    resp = fetcher.get("https://shop.example/s", deadline=clock.t + 2.5)
    assert resp.status_code == 503            # returned for the caller to report, not retried past the deadline
    assert clock.t <= 102.5 and route.call_count < 6
    fetcher.close()


@respx.mock
def test_a_long_retry_after_puts_the_host_in_cool_down():
    route = respx.get("https://busy.example/p.js").mock(return_value=httpx.Response(429, headers={"retry-after": "60"}))
    fetcher = HttpFetcher(timeout=2, headers={}, max_retries=2)
    assert fetcher.get("https://busy.example/p.js").status_code == 429
    with pytest.raises(http_mod.HostCoolingDown) as exc:
        fetcher.get("https://busy.example/other.js")
    assert route.call_count == 1 and 50 < exc.value.seconds <= 60   # no second request reached the host
    fetcher.close()


@respx.mock
def test_per_attempt_timeout_is_capped_by_the_deadline():
    seen = {}

    def capture(request):
        seen["timeout"] = request.extensions["timeout"]["read"]
        return httpx.Response(200, json={})
    respx.get("https://shop.example/t").mock(side_effect=capture)
    clock = FakeClock()
    fetcher = HttpFetcher(timeout=8, headers={}, clock=clock, sleep=clock.sleep)
    fetcher.get("https://shop.example/t", deadline=clock.t + 1.5)
    assert seen["timeout"] == pytest.approx(1.5)
    fetcher.close()
