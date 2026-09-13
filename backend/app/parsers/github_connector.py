"""
Developer Deck proof-of-concept connector: turns a GitHub user/org page
(or a single repo page) into a source. This is the connector that proves
ShopDeck's core abstraction — connector -> NormalizedProduct -> search/
save/alert — isn't actually shopping-specific; a repo just isn't a
product with a price, and the pipeline doesn't care.

Unlike the shopping connectors, this hits a real, always-reachable public
API (api.github.com) rather than an arbitrary storefront, so it's the one
connector in this codebase with genuine live-network integration test
coverage rather than only a local mock server.

Unauthenticated GitHub API calls are rate-limited to 60/hour per IP —
handled explicitly below (a 403 with a rate-limit message becomes a
StoreUnavailable, not a crash, consistent with every other connector's
reliability contract).
"""
from __future__ import annotations

from urllib.parse import urlparse

import httpx

from app.parsers.base import (
    StoreConnector, NormalizedProduct, ParsedAvailability,
    ConnectionCheckResult, StoreUnavailable,
)

API_BASE = "https://api.github.com"
PER_PAGE = 100


def _parse_owner_and_repo(store_url: str) -> tuple[str, str | None]:
    path_parts = [p for p in urlparse(store_url).path.split("/") if p]
    if not path_parts:
        raise ValueError("Not a valid GitHub profile or repo URL")
    owner = path_parts[0]
    repo = path_parts[1] if len(path_parts) > 1 else None
    return owner, repo


class GitHubConnector(StoreConnector):
    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.timeout,
            headers={
                "User-Agent": self.user_agent,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            follow_redirects=True,
        )

    def check(self) -> ConnectionCheckResult:
        try:
            owner, repo = _parse_owner_and_repo(self.store_url)
        except ValueError as exc:
            return ConnectionCheckResult(ok=False, detail=str(exc))

        try:
            with self._client() as client:
                resp = client.get(f"{API_BASE}/users/{owner}")
                rate_limit_error = _rate_limit_error(resp)
                if rate_limit_error:
                    return ConnectionCheckResult(ok=False, detail=rate_limit_error)
                if resp.status_code == 404:
                    return ConnectionCheckResult(ok=False, detail=f"No GitHub user or org named '{owner}'")
                if resp.status_code != 200:
                    return ConnectionCheckResult(ok=False, detail=f"GitHub API returned {resp.status_code}")

                data = resp.json()
                display_name = data.get("name") or owner
                store_name = f"{display_name}/{repo}" if repo else display_name

                return ConnectionCheckResult(
                    ok=True,
                    store_name=store_name,
                    logo_url=data.get("avatar_url"),
                    banner_url=None,
                    accent_color="#7B7FEB",  # GitHub-ish indigo, kept inside the app's pastel range
                )
        except httpx.HTTPError as exc:
            return ConnectionCheckResult(ok=False, detail=str(exc))

    def fetch_products(self, *, limit: int) -> list[NormalizedProduct]:
        owner, repo = _parse_owner_and_repo(self.store_url)

        try:
            with self._client() as client:
                if repo:
                    resp = client.get(f"{API_BASE}/repos/{owner}/{repo}")
                    rate_limit_error = _rate_limit_error(resp)
                    if rate_limit_error:
                        raise StoreUnavailable(rate_limit_error)
                    if resp.status_code != 200:
                        raise StoreUnavailable(f"GitHub API returned {resp.status_code} for {owner}/{repo}")
                    normalized = _safe_normalize(resp.json())
                    return [normalized] if normalized else []

                # Owner mode: is this a user or an organization? Each has
                # its own repo-listing endpoint.
                owner_resp = client.get(f"{API_BASE}/users/{owner}")
                rate_limit_error = _rate_limit_error(owner_resp)
                if rate_limit_error:
                    raise StoreUnavailable(rate_limit_error)
                if owner_resp.status_code != 200:
                    raise StoreUnavailable(f"GitHub API returned {owner_resp.status_code} for user '{owner}'")
                is_org = owner_resp.json().get("type") == "Organization"
                list_path = f"/orgs/{owner}/repos" if is_org else f"/users/{owner}/repos"

                results: list[NormalizedProduct] = []
                page = 1
                while len(results) < limit:
                    resp = client.get(
                        f"{API_BASE}{list_path}",
                        params={"per_page": PER_PAGE, "page": page, "sort": "updated", "type": "public"},
                    )
                    rate_limit_error = _rate_limit_error(resp)
                    if rate_limit_error:
                        if not results:
                            raise StoreUnavailable(rate_limit_error)
                        break  # got some data already this refresh — treat as partial rather than failing outright
                    if resp.status_code != 200:
                        if page == 1:
                            raise StoreUnavailable(f"GitHub API returned {resp.status_code}")
                        break

                    repos = resp.json()
                    if not repos:
                        break
                    for raw in repos:
                        normalized = _safe_normalize(raw)
                        if normalized:
                            results.append(normalized)
                        if len(results) >= limit:
                            break
                    if len(repos) < PER_PAGE:
                        break
                    page += 1

                return results
        except httpx.HTTPError as exc:
            raise StoreUnavailable(str(exc)) from exc


def _rate_limit_error(resp: httpx.Response) -> str | None:
    if resp.status_code == 403 and resp.headers.get("x-ratelimit-remaining") == "0":
        return "GitHub API rate limit reached for this connection — try refreshing again later"
    if resp.status_code == 403 and "rate limit" in resp.text.lower():
        return "GitHub API rate limit reached for this connection — try refreshing again later"
    return None


def _safe_normalize(raw: dict) -> NormalizedProduct | None:
    try:
        return _normalize(raw)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _normalize(raw: dict) -> NormalizedProduct:
    owner_info = raw.get("owner") or {}
    tags = list(raw.get("topics") or [])
    language = raw.get("language")
    if language:
        tags = [language] + tags

    return NormalizedProduct(
        source_id=str(raw["id"]),
        name=raw.get("full_name") or raw["name"],
        price=None,
        currency=None,
        images=[owner_info["avatar_url"]] if owner_info.get("avatar_url") else [],
        product_url=raw["html_url"],
        availability=ParsedAvailability.OUT_OF_STOCK if raw.get("archived") else ParsedAvailability.IN_STOCK,
        # Repos don't have "stock" — availability is repurposed here to mean
        # "actively maintained" (in_stock) vs. "archived" (out_of_stock),
        # which is the closest real analogue and keeps the field meaningful
        # rather than always UNKNOWN.
        description=(raw.get("description") or "").strip()[:2000] or None,
        brand=owner_info.get("login"),
        tags=tags,
        variants=[],
        raw_attributes={
            "kind": "repo",
            "stars": raw.get("stargazers_count", 0),
            "forks": raw.get("forks_count", 0),
            "open_issues": raw.get("open_issues_count", 0),
            "language": language,
            "is_fork": bool(raw.get("fork")),
            "archived": bool(raw.get("archived")),
            "pushed_at": raw.get("pushed_at"),
        },
    )
