"""
OPT-IN live retailer tests. Never part of the default run or CI.

    LIVE_RETAILER_TESTS=1 pytest tests/test_discovery_live.py -v -s

Each case: real robots.txt check -> add the store to the TEST database ->
one real search through the full pipeline (predictive search + at most
`DETAIL_LIMIT` product-page fetches) -> extraction -> persistence -> ranked
API-shaped results. About 1 + DETAIL_LIMIT requests per store.

Stores are configurable: LIVE_SHOPIFY_STORES="https://a.example|category|query;..."
The defaults are Indian Shopify merchants whose robots.txt allowed these
paths when this test was written; a store that now disallows them is
reported as SKIPPED (blocked by robots), never forced.
"""
import os
import uuid

import pytest

from app.config import get_settings

pytestmark = [pytest.mark.db, pytest.mark.skipif(os.environ.get("LIVE_RETAILER_TESTS") != "1", reason="live retailer tests are opt-in (LIVE_RETAILER_TESTS=1)")]

DETAIL_LIMIT = 2
DEFAULT_STORES = [
    ("https://nobero.com", "apparel.tops.tshirt", "Find a durable oversized cotton T-shirt under ₹1,500."),
    ("https://campusshoes.com", "footwear.athletic.running_shoes", "Find comfortable daily running shoes under ₹5,000."),
]


def stores():
    raw = os.environ.get("LIVE_SHOPIFY_STORES")
    if not raw:
        return DEFAULT_STORES
    return [tuple(part.split("|")) for part in raw.split(";") if part.strip()]


@pytest.fixture(autouse=True)
def real_network(monkeypatch):
    """The suite's defaults allow private-network fetches and disable host
    rate limits for local mock servers; live tests restore production-like
    guards: SSRF checks on, 1 request/s per host."""
    from app.parsers import http as http_mod
    monkeypatch.setattr(http_mod.settings, "allow_private_network_fetch", False)
    monkeypatch.setattr(http_mod.settings, "http_rate_limit_per_host", 1.0)
    monkeypatch.setattr(http_mod.settings, "http_retry_base_seconds", 1.0)
    http_mod._budgets.clear()


@pytest.mark.parametrize("url, category, query", stores())
def test_live_shopify_search_end_to_end(url, category, query):
    from app.database.session import SessionLocal
    from app.discovery import service
    from app.discovery.admin import add_shopify
    from app.discovery.query import interpret
    from app.discovery.search import DiscoverySearch, ensure_categories
    from app.models.discovery import Listing, ResearchSession
    from app.services.current_user import get_or_create_default_user

    with SessionLocal() as db:
        ensure_categories(db)
        user_id = get_or_create_default_user(db).id
        retailer = add_shopify(db, url, name=url.split("//")[1], categories=[category.split(".")[0]])
        print(f"\n[{url}] access check: {retailer.status} {retailer.status_detail or ''}")
        if retailer.status != "live":
            pytest.skip(f"{url}: blocked by policy ({retailer.status_detail})")
        key = retailer.key

    sq = interpret(query)
    assert sq.category == category
    settings = get_settings().model_copy(update={"discovery_detail_fetch_limit": DETAIL_LIMIT, "discovery_search_deadline_seconds": 25.0,
                                                 "discovery_retailer_timeout_seconds": 20.0})
    run = DiscoverySearch(settings=settings).run(sq, user_id=user_id, retailer_keys=[key])
    outcome = run.outcomes[key]
    print(f"[{url}] status={outcome.status} results={len(outcome.listing_ids)} latency={outcome.latency_ms}ms "
          f"first_result={outcome.first_result_ms}ms issues={outcome.issues[:3]}")
    assert outcome.status == "ok", outcome.detail
    assert outcome.listing_ids

    with SessionLocal() as db:
        listings = db.query(Listing).filter(Listing.id.in_(outcome.listing_ids)).all()
        assert all(l.url.startswith(url) for l in listings)                  # source attribution
        assert all(l.currency == "INR" for l in listings)
        detailed = [l for l in listings if l.extraction_status == "detailed"]
        detail_issues = [i for i in outcome.issues if i["kind"] == "detail_failed"]
        if not detailed:
            # Some stores answer product-page requests from bots with 429 +
            # Retry-After. That must be honoured (cool-down, no retry storm)
            # and reported, not worked around.
            assert detail_issues and all("rate_limited" in i["detail"] for i in detail_issues), outcome.issues
            print(f"[{url}] product pages: rate-limited by the store (Retry-After honoured); search-level data only")
        else:
            print(f"[{url}] product pages fetched: {len(detailed)}")
        session = ResearchSession(id=uuid.uuid4(), user_id=user_id, original_query=sq.original, category_key=sq.category,
                                  structured=sq.model_dump(mode="json"), versions=[], status="done",
                                  summary={"listing_ids": [str(i) for i in run.listing_ids]})
        db.add(session)
        db.commit()
        body = service.results(db, session)
    print(f"[{url}] ranked: {body['counts']} excluded={body['excluded_reasons']}")
    for r in body["results"][:5]:
        attrs = {k: v["v"] for k, v in r["attributes"].items()}
        print(f"   {r['ranking']['status']:8} ₹{r['price']} {r['title'][:50]!r} {attrs} drawbacks={r['ranking']['drawbacks'][:2]}")
    assert body["total"] >= 1
    # Hard constraints are honoured: nothing over budget is ranked.
    assert all(r["price"] is None or r["price"] <= float(sq.budget.max) for r in body["results"])
