"""
Access-policy gate for retailers: robots.txt compliance for the exact paths
a connector will request.

`urllib.robotparser` ignores `*` / `$` wildcards (it would miss a rule like
`Disallow: /*.json`), so this implements the RFC 9309 matching rules:
  * the group for our user agent if present, else `*`
  * longest matching pattern wins; Allow wins a tie
  * `*` matches any sequence, a trailing `$` anchors the end
A robots.txt that can't be fetched (network error, 5xx) means "don't
know" -> the retailer is not enabled. A 404 means no restrictions (RFC 9309
§2.3.1.3). Terms-of-service review is a human step; the result records
that it is still required.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from app.parsers.http import HttpFetcher

USER_AGENT_TOKEN = "shopdeckbot"


@dataclass
class RobotsRules:
    rules: list[tuple[str, str]] = field(default_factory=list)   # (allow|disallow, pattern)

    def allowed(self, path: str) -> tuple[bool, str | None]:
        best: tuple[int, bool, str] | None = None
        for kind, pattern in self.rules:
            if pattern == "" and kind == "disallow":
                continue  # "Disallow:" (empty) allows everything
            if _matches(pattern, path):
                allow = kind == "allow"
                key = (len(pattern), allow)
                if best is None or key > (best[0], best[1]):
                    best = (len(pattern), allow, f"{kind.title()}: {pattern}")
        if best is None:
            return True, None
        return best[1], best[2]


def _matches(pattern: str, path: str) -> bool:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    regex = "^" + ".*".join(re.escape(part) for part in body.split("*")) + ("$" if anchored else "")
    return re.match(regex, path) is not None


def parse_robots(text: str, agent: str = USER_AGENT_TOKEN) -> RobotsRules:
    groups: list[tuple[list[str], list[tuple[str, str]]]] = []
    agents: list[str] = []
    rules: list[tuple[str, str]] = []
    last_was_agent = False
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (x.strip() for x in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if not last_was_agent and (agents or rules):
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(value.lower())
            last_was_agent = True
        elif key in ("allow", "disallow"):
            rules.append((key, value))
            last_was_agent = False
        else:
            last_was_agent = False
    if agents or rules:
        groups.append((agents, rules))
    specific = [r for a, r in groups if any(agent in x for x in a if x != "*")]
    chosen = specific or [r for a, r in groups if "*" in a]
    return RobotsRules([rule for group in chosen for rule in group])


def check_access(base_url: str, paths: list[str], *, fetcher: HttpFetcher | None = None) -> dict:
    """Fetch robots.txt once and evaluate each path a connector will use.
    Returns a JSON-able record stored in retailers.access_check."""
    host = urlparse(base_url).hostname or ""
    robots_url = f"{urlparse(base_url).scheme or 'https'}://{host}/robots.txt"
    own = fetcher is None
    alt = host[4:] if host.startswith("www.") else "www." + host   # apex <-> www redirects are common
    fetcher = fetcher or HttpFetcher(timeout=8, headers={"User-Agent": "ShopDeckBot/0.2"}, max_retries=1, allowed_hosts={host, alt})
    record = {"robots_url": robots_url, "checked_at": datetime.now(timezone.utc).isoformat(), "paths": {},
              "terms_review": "required (manual)", "user_agent": USER_AGENT_TOKEN}
    try:
        resp = fetcher.get(robots_url)
        if resp.status_code == 404:
            rules, record["robots"] = RobotsRules(), "absent (404): no restrictions"
        elif resp.status_code >= 400:
            record.update(allowed=False, robots=f"unavailable (HTTP {resp.status_code})")
            return record
        else:
            rules, record["robots"] = parse_robots(resp.text), "fetched"
    except httpx.HTTPError as exc:
        record.update(allowed=False, robots=f"unreachable: {type(exc).__name__}")
        return record
    finally:
        if own:
            fetcher.close()
    ok_all = True
    for p in paths:
        ok, rule = rules.allowed(p)
        record["paths"][p] = {"allowed": ok, "rule": rule}
        ok_all &= ok
    record["allowed"] = ok_all
    return record
