"""
Outbound HTTP for store connectors: SSRF protection, per-host rate limiting
and concurrency limits, and retries for transient failures.

* SSRF: store URLs are user input. Every request — including each redirect
  hop — is checked by an httpx request hook that resolves the host and
  refuses loopback, private (RFC 1918 / ULA), link-local (incl. cloud
  metadata 169.254.169.254), reserved, multicast and unspecified addresses.
  The connection itself goes through `_ValidatingBackend`, which resolves
  the host once, rejects any non-public address and connects to exactly the
  IP it validated (TLS still verifies the original hostname). A DNS-rebinding
  answer that changes between the hook's check and the connect can therefore
  not redirect the socket.
  `allow_private_network_fetch` disables both checks (tests, local dev stores).

* Host allow-list: discovery connectors pass `allowed_hosts`, so even a
  redirect can't take a retailer connector off the retailer's own domains.

* Cool-down: a 429/503 whose Retry-After is longer than we'll sleep marks
  the host as cooling down until then; further requests to it in this
  process fail fast with HostCoolingDown instead of hitting it again.

* Deadlines: `get(..., deadline=monotonic_time)` caps each attempt's timeout
  at the time remaining and never sleeps for a retry past the deadline.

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

import httpcore
import httpx

from app.config import get_settings

settings = get_settings()

RETRY_STATUSES = {429, 502, 503, 504}


class BlockedDestination(httpx.TransportError):
    """The URL resolves to an address ShopDeck refuses to fetch (SSRF guard)."""


class HostCoolingDown(httpx.TransportError):
    """The host asked us (Retry-After) not to call it again yet."""

    def __init__(self, host: str, seconds: float):
        super().__init__(f"{host} asked to wait {seconds:.0f}s more (Retry-After)")
        self.host, self.seconds = host, seconds


class DeadlineExceeded(httpx.TimeoutException):
    """The caller's deadline passed before (another) attempt could start."""


def resolve_public(host: str, port: int) -> list[str]:
    """Resolve `host` and return its addresses, refusing if ANY of them is
    non-public (loopback, private, link-local/metadata, reserved, multicast)."""
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise BlockedDestination(f"Could not resolve host {host!r}") from exc
    addresses = []
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if getattr(address, "ipv4_mapped", None):
            address = address.ipv4_mapped
        if not address.is_global or address.is_multicast:
            raise BlockedDestination(f"Refusing to fetch {host!r}: it resolves to non-public address {address}")
        addresses.append(str(address))
    if not addresses:
        raise BlockedDestination(f"Could not resolve host {host!r}")
    return addresses


def check_destination(url: str) -> None:
    if settings.allow_private_network_fetch:
        return
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        raise BlockedDestination(f"URL has no host: {url!r}")
    if parsed.scheme not in ("http", "https"):
        raise BlockedDestination(f"Only http(s) URLs may be fetched, got {parsed.scheme!r}")
    resolve_public(host, parsed.port or (443 if parsed.scheme == "https" else 80))


class _ValidatingBackend(httpcore.NetworkBackend):
    """Resolve + validate at connect time and connect to the validated IP."""

    def __init__(self, inner: httpcore.NetworkBackend | None = None):
        self._inner = inner or httpcore.SyncBackend()

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        target = host if settings.allow_private_network_fetch else resolve_public(host, port)[0]
        return self._inner.connect_tcp(target, port, timeout=timeout, local_address=local_address, socket_options=socket_options)

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise BlockedDestination("unix sockets are never fetched")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


def _install_validating_backend(client: httpx.Client) -> bool:
    """Swap the connection pool's network backend. Uses httpcore internals
    (ConnectionPool._network_backend, present in httpcore 1.x); if they ever
    move, the request hook still applies and this returns False (tested)."""
    pool = getattr(getattr(client, "_transport", None), "_pool", None)
    if pool is None or not hasattr(pool, "_network_backend"):
        return False
    pool._network_backend = _ValidatingBackend(pool._network_backend)
    return True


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
        self.cooldown_until = 0.0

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
                 sleep=time.sleep, rng: random.Random | None = None, allowed_hosts: set[str] | None = None,
                 clock=time.monotonic, transport: httpx.BaseTransport | None = None):
        self.max_retries = settings.http_max_retries if max_retries is None else max_retries
        self._sleep = sleep
        self._clock = clock
        self._rng = rng or random.Random()
        self.timeout = timeout
        self.allowed_hosts = {h.lower() for h in allowed_hosts} if allowed_hosts else None
        hooks = [_guard_request]
        if self.allowed_hosts:
            hooks.insert(0, self._guard_host)
        self._client = httpx.Client(timeout=timeout, headers=headers, follow_redirects=True,
                                    event_hooks={"request": hooks}, transport=transport)
        self.pinned = transport is None and _install_validating_backend(self._client)
        self.retries = 0  # observable for tests / diagnostics

    def _guard_host(self, request: httpx.Request) -> None:
        host = (request.url.host or "").lower()
        if host not in self.allowed_hosts:
            raise BlockedDestination(f"{host!r} is not an allowed host for this connector")

    def __enter__(self) -> "HttpFetcher":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _backoff(self, attempt: int) -> float:
        ceiling = settings.http_retry_base_seconds * (2 ** attempt)
        return ceiling / 2 + self._rng.uniform(0, ceiling / 2)

    def get(self, url: str, *, deadline: float | None = None, **kwargs) -> httpx.Response:
        host = urlparse(url).netloc.lower()
        budget = host_budget(host)
        attempt = 0
        while True:
            wait_left = budget.cooldown_until - time.monotonic()
            if wait_left > 0:
                raise HostCoolingDown(host, wait_left)
            budget.acquire_token(self._sleep)
            if deadline is not None:
                remaining = deadline - self._clock()
                if remaining <= 0.05:
                    raise DeadlineExceeded(f"deadline passed before requesting {host}")
                kwargs["timeout"] = min(self.timeout, remaining)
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
                        budget.cooldown_until = max(budget.cooldown_until, time.monotonic() + hinted)
                        return response  # server wants us gone for longer than we'll wait: report it
                    delay = max(delay, hinted)
            if deadline is not None and self._clock() + delay >= deadline:
                if response is not None:
                    return response  # no time left to retry: the caller reports it
                raise DeadlineExceeded(f"deadline passed while retrying {host}")
            attempt += 1
            self.retries += 1
            self._sleep(delay)
