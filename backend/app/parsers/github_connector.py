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
    ConnectionCheckResult, StoreUnavailable, FetchResult, FetchIssue, FetchIssueKind,
)

from app.parsers.http import HttpFetcher

API_BASE = "https://api.github.com"
PER_PAGE = 100


GITHUB_HOSTS = {"github.com", "www.github.com"}


def _parse_owner_and_repo(store_url: str) -> tuple[str, str | None]:
    parsed = urlparse(store_url)
    # Only github.com URLs are GitHub sources. Without this, detection (which
    # tries every connector) treated ANY URL's first path segment as a GitHub
    # username, e.g. http://169.254.169.254/latest/... became user "latest".
    if (parsed.hostname or "").lower() not in GITHUB_HOSTS:
        raise ValueError("Not a github.com URL")
    path_parts = [p for p in parsed.path.split("/") if p]
    if not path_parts:
        raise ValueError("Not a valid GitHub profile or repo URL")
    owner = path_parts[0]
    repo = path_parts[1] if len(path_parts) > 1 else None
    return owner, repo


class GitHubConnector(StoreConnector):
    def _client(self) -> HttpFetcher:
        # SSRF guard, per-host rate limit/concurrency and transient-error retries: see parsers/http.py
        return HttpFetcher(timeout=self.timeout, headers={
                "User-Agent": self.user_agent,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            })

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

    def fetch_products(self, *, limit: int) -> FetchResult:
        """
        Same completeness rule as Shopify: complete only once the end of the
        repo listing was observed. A rate limit (or any failure) after page 1
        returns what was fetched with complete=False — previously it was
        returned as if it were the whole listing, which got the unfetched
        repos deactivated. Failures before any repo is fetched raise
        StoreUnavailable.
        """
        owner, repo = _parse_owner_and_repo(self.store_url)

        with self._client() as client:
            if repo:
                return self._fetch_single_repo(client, owner, repo)

            # Owner mode: is this a user or an organization? Each has
            # its own repo-listing endpoint.
            try:
                owner_resp = client.get(f"{API_BASE}/users/{owner}")
            except httpx.HTTPError as exc:
                raise StoreUnavailable(str(exc)) from exc
            rate_limit_error = _rate_limit_error(owner_resp)
            if rate_limit_error:
                raise StoreUnavailable(rate_limit_error)
            if owner_resp.status_code != 200:
                raise StoreUnavailable(f"GitHub API returned {owner_resp.status_code} for user '{owner}'")
            try:
                is_org = owner_resp.json().get("type") == "Organization"
            except (ValueError, AttributeError) as exc:
                raise StoreUnavailable(f"Unrecognizable GitHub user payload: {exc}") from exc
            list_url = f"{API_BASE}{f'/orgs/{owner}/repos' if is_org else f'/users/{owner}/repos'}"

            results: list[NormalizedProduct] = []
            errors: list[FetchIssue] = []
            skipped = 0
            pages_fetched = 0
            reached_end = False
            page = 1
            max_pages = limit // PER_PAGE + 5

            while True:
                if page > max_pages:
                    errors.append(FetchIssue(FetchIssueKind.LIMIT_REACHED, f"stopped after {max_pages} pages without reaching the end", list_url))
                    break
                try:
                    resp = client.get(list_url, params={"per_page": PER_PAGE, "page": page, "sort": "updated", "type": "public"})
                except httpx.HTTPError as exc:
                    if page == 1:
                        raise StoreUnavailable(str(exc)) from exc
                    errors.append(FetchIssue(FetchIssueKind.HTTP_ERROR, f"page {page}: {exc}", list_url))
                    break

                rate_limit_error = _rate_limit_error(resp)
                if rate_limit_error:
                    if page == 1:
                        raise StoreUnavailable(rate_limit_error)
                    errors.append(FetchIssue(FetchIssueKind.RATE_LIMITED, f"page {page}: {rate_limit_error}", list_url))
                    break
                if resp.status_code != 200:
                    if page == 1:
                        raise StoreUnavailable(f"GitHub API returned {resp.status_code}")
                    errors.append(FetchIssue(FetchIssueKind.BAD_STATUS, f"page {page} returned {resp.status_code}", list_url))
                    break

                try:
                    repos = resp.json()
                    if not isinstance(repos, list):
                        raise TypeError("repo listing is not a list")
                except (ValueError, TypeError) as exc:
                    if page == 1:
                        raise StoreUnavailable(f"Unrecognizable GitHub repo listing: {exc}") from exc
                    errors.append(FetchIssue(FetchIssueKind.MALFORMED_PAGE, f"page {page}: {exc}", list_url))
                    break

                pages_fetched += 1
                if not repos:
                    reached_end = True
                    break

                consumed_all = True
                for raw in repos:
                    if len(results) >= limit:
                        consumed_all = False
                        break
                    normalized = _safe_normalize(raw)
                    if normalized is None:
                        skipped += 1
                    else:
                        results.append(normalized)

                if consumed_all and len(repos) < PER_PAGE:
                    reached_end = True
                    break
                if len(results) >= limit:
                    errors.append(FetchIssue(
                        FetchIssueKind.LIMIT_REACHED,
                        f"reached max_products_per_store={limit} before the end of the listing", list_url,
                    ))
                    break
                page += 1

        complete = reached_end and not errors
        return FetchResult(
            products=results,
            complete=complete,
            errors=errors,
            pages_fetched=pages_fetched,
            skipped_malformed=skipped,
            checkpoint=None if complete else {"next_page": page},
        )

    def _fetch_single_repo(self, client: httpx.Client, owner: str, repo: str) -> FetchResult:
        url = f"{API_BASE}/repos/{owner}/{repo}"
        try:
            resp = client.get(url)
        except httpx.HTTPError as exc:
            raise StoreUnavailable(str(exc)) from exc
        rate_limit_error = _rate_limit_error(resp)
        if rate_limit_error:
            raise StoreUnavailable(rate_limit_error)
        if resp.status_code != 200:
            raise StoreUnavailable(f"GitHub API returned {resp.status_code} for {owner}/{repo}")
        try:
            normalized = _safe_normalize(resp.json())
        except ValueError:
            normalized = None
        if normalized is None:
            # Not "the repo has no products": we couldn't read it.
            return FetchResult(
                products=[], complete=False, pages_fetched=1, skipped_malformed=1,
                errors=[FetchIssue(FetchIssueKind.MALFORMED_PAGE, "repository payload could not be normalized", url)],
            )
        return FetchResult(products=[normalized], complete=True, pages_fetched=1)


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
