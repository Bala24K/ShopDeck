"""
Outbound HTTP for store connectors: SSRF protection, per-host rate limiting
and concurrency limits, and retries for transient failures.

* SSRF: store URLs are user input. Every request — including each redirect
  hop — is checked by an httpx request hook that resolves the host and
  refuses loopback, private (RFC 1918 / ULA), link-local (incl. cloud
  metadata 169.254.169.254), reserved, multicast and unspecified addresses.
  Limitation: the check resolves DNS separately from httpx's own connection,
  so a DNS-rebinding attacker with a very short TTL could still race it.
  `allow_private_network_fetch` disables the check (tests, local dev stores).

* Rate limiting: a token bucket per host shared by every connector and
  thread in the process, plus a per-host semaphore capping concurrency.
  (Per-process only: separate worker processes each get their own budget.)

* Retries: 429 and 502/503/504 responses and transport errors are retried
  with exponential backoff and jitter. Retry-After (seconds or HTTP date) is
  honoured; if it asks for longer than http_retry_max_sleep_seconds the
  response is returned instead of sleeping that long, and the connector
  records the fetch as incomplete/rate-limited.
"""
from __future__ import annotations

import ipaddress
import random
import socket
import threading
import time
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from app.config import get_settings

settings = get_settings()

RETRY_STATUSES = {429, 502, 503, 504}


class BlockedDestination(httpx.TransportError):
    """The URL resolves to an address ShopDeck refuses to fetch (SSRF guard)."""


def check_destination(url: str) -> None:
    if settings.allow_private_network_fetch:
        return
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        raise BlockedDestination(f"URL has no host: {url!r}")
    if parsed.scheme not in ("http", "https"):
        raise BlockedDestination(f"Only http(s) URLs may be fetched, got {parsed.scheme!r}")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise BlockedDestination(f"Could not resolve host {host!r}") from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if getattr(address, "ipv4_mapped", None):
            address = address.ipv4_mapped
        if not address.is_global or address.is_multicast:
            raise BlockedDestination(f"Refusing to fetch {host!r}: it resolves to non-public address {address}")


def _guard_request(request: httpx.Request) -> None:
    check_destination(str(request.url))


class _HostBudget:
    """Token bucket + concurrency semaphore for one host."""

    def __init__(self, rate: float, burst: int, concurrency: int):
        self.rate = rate
        self.capacity = float(burst)
        self.tokens = float(burst)
        self.updated = time.monotonic()
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(concurrency)

    def acquire_token(self, sleep=time.sleep) -> None:
        if self.rate <= 0:
            return
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                wait = (1 - self.tokens) / self.rate
            sleep(wait)


_budgets: dict[str, _HostBudget] = {}
_budgets_lock = threading.Lock()


def host_budget(host: str) -> _HostBudget:
    with _budgets_lock:
        budget = _budgets.get(host)
        if budget is None:
            budget = _budgets[host] = _HostBudget(
                settings.http_rate_limit_per_host, settings.http_rate_limit_burst, settings.http_max_concurrency_per_host,
            )
        return budget


def retry_after_seconds(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


class HttpFetcher:
    """Drop-in for the subset of httpx.Client the connectors use (`get`,
    context manager). Thread-safe: one instance can serve a crawl pool."""

    def __init__(self, *, timeout: float, headers: dict[str, str], max_retries: int | None = None,
                 sleep=time.sleep, rng: random.Random | None = None):
        self.max_retries = settings.http_max_retries if max_retries is None else max_retries
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._client = httpx.Client(timeout=timeout, headers=headers, follow_redirects=True,
                                    event_hooks={"request": [_guard_request]})
        self.retries = 0  # observable for tests / diagnostics

    def __enter__(self) -> "HttpFetcher":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _backoff(self, attempt: int) -> float:
        ceiling = settings.http_retry_base_seconds * (2 ** attempt)
        return ceiling / 2 + self._rng.uniform(0, ceiling / 2)

    def get(self, url: str, **kwargs) -> httpx.Response:
        host = urlparse(url).netloc.lower()
        budget = host_budget(host)
        attempt = 0
        while True:
            budget.acquire_token(self._sleep)
            with budget.slots:
                try:
                    response = self._client.get(url, **kwargs)
                except BlockedDestination:
                    raise  # never retried
                except httpx.TransportError:
                    if attempt >= self.max_retries:
                        raise
                    response = None
            if response is not None and response.status_code not in RETRY_STATUSES:
                return response
            if attempt >= self.max_retries:
                return response
            delay = self._backoff(attempt)
            if response is not None:
                hinted = retry_after_seconds(response)
                if hinted is not None:
                    if hinted > settings.http_retry_max_sleep_seconds:
                        return response  # server wants us gone for longer than we'll wait: report it
                    delay = max(delay, hinted)
            attempt += 1
            self.retries += 1
            self._sleep(delay)
