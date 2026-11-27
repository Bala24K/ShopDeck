"""
Search orchestration against the test database with fixture connectors:
fan-out, partial failure, deadlines, cancellation, caching (fresh/stale/
negative), idempotent persistence, price history, concurrency, ranking and
the API/SSE surface.
"""
import threading
import time
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.database.session import SessionLocal
from app.discovery.connectors import registry as connector_registry
from app.discovery.connectors.base import ConnectorErrorKind, ConnectorStatus
from app.discovery.query import interpret
from app.discovery.search import DiscoverySearch
from app.models.discovery import Listing, PriceObservation, QueryCache, Retailer
from app.models.job import Job
from app.services.current_user import get_or_create_default_user
from tests.discovery_fakes import BEHAVIOURS, Behaviour, FixtureConnector, laptop, tee

pytestmark = pytest.mark.db

LAPTOPS = [
    laptop("l1", "ASUS TUF Gaming F15 RTX 4060 16GB DDR5 512GB SSD 15.6\" 144Hz", 84990),
    laptop("l2", "Acer Nitro V RTX 4050 16GB DDR5 512GB SSD", 72990),
    laptop("l3", "HP Victus RTX 4060 laptop", 88990),               # RAM not stated
    laptop("l4", "MSI Katana RTX 4060 16GB DDR5 1TB SSD", 99990),   # over budget
]


@pytest.fixture(autouse=True)
def fixture_connector():
    connector_registry.register(FixtureConnector)
    BEHAVIOURS.clear()
    yield
    connector_registry.unregister("test_fixture")
    BEHAVIOURS.clear()


@pytest.fixture
def user_id():
    with SessionLocal() as s:
        return get_or_create_default_user(s).id


def add_retailer(key, *, status="live", categories=(), name=None, behaviour=None):
    BEHAVIOURS[key] = behaviour or Behaviour()
    with SessionLocal() as s:
        r = Retailer(key=key, name=name or key, connector_type="test_fixture", base_url=f"https://{key}.invalid",
                     region="IN", currency="INR", categories=list(categories), status=status)
        s.add(r)
        s.commit()
        return r.id


def settings(**over):
    from app.config import get_settings
    return get_settings().model_copy(update={"discovery_search_deadline_seconds": 5.0, "discovery_retailer_timeout_seconds": 4.0, **over})


def count(model):
    with SessionLocal() as s:
        return s.execute(select(func.count()).select_from(model)).scalar_one()


LAPTOP_Q = "RTX 4060 laptop with 16GB RAM under 90000 rupees"


# ------------------------------------------------------------------ fan-out & failures

def test_one_failing_retailer_does_not_block_the_others(user_id):
    add_retailer("good", behaviour=Behaviour(pages=[LAPTOPS]))
    add_retailer("down", behaviour=Behaviour(fail=ConnectorErrorKind.UNAVAILABLE))
    add_retailer("buggy", behaviour=Behaviour(crash=True))
    events = []
    run = DiscoverySearch(settings=settings()).run(interpret(LAPTOP_Q), user_id=user_id, on_event=events.append)
    assert run.outcomes["good"].status == "ok" and len(run.outcomes["good"].listing_ids) == 3   # l4 filtered server-side (price_max)
    assert run.outcomes["down"].status == "failed" and "unavailable" in run.outcomes["down"].detail
    assert run.outcomes["buggy"].status == "failed" and "internal error" in run.outcomes["buggy"].detail
    assert any(e["type"] == "results" and e["retailer"] == "good" for e in events)
    assert events[-1]["type"] == "done"


def test_a_slow_retailer_times_out_without_delaying_the_rest(user_id):
    add_retailer("fast", behaviour=Behaviour(pages=[LAPTOPS[:1]]))
    add_retailer("slow", behaviour=Behaviour(pages=[LAPTOPS[1:2]], delay=10))
    t0 = time.monotonic()
    run = DiscoverySearch(settings=settings(discovery_search_deadline_seconds=1.5, discovery_retailer_timeout_seconds=1.0)).run(
        interpret(LAPTOP_Q), user_id=user_id)
    elapsed = time.monotonic() - t0
    assert run.outcomes["fast"].status == "ok"
    assert run.outcomes["slow"].status == "timeout"
    assert elapsed < 3.0
    assert run.first_result_ms is not None and run.first_result_ms < 1500


def test_retailers_that_cannot_run_are_reported_not_searched(user_id):
    add_retailer("needs-keys", status="awaiting_credentials")
    add_retailer("off", status="disabled")
    add_retailer("live", behaviour=Behaviour(pages=[LAPTOPS[:1]]))
    run = DiscoverySearch(settings=settings()).run(interpret(LAPTOP_Q), user_id=user_id)
    assert run.outcomes["needs-keys"].status == "awaiting_credentials"
    assert run.outcomes["off"].status == "disabled"
    assert BEHAVIOURS["needs-keys"].calls == 0 and run.outcomes["live"].status == "ok"


def test_retailers_are_selected_by_category(user_id):
    add_retailer("fashion", categories=["apparel"], behaviour=Behaviour(pages=[[tee("t1", "Oversized cotton tee", 999)]]))
    add_retailer("electronics", categories=["electronics"], behaviour=Behaviour(pages=[LAPTOPS[:1]]))
    run = DiscoverySearch(settings=settings()).run(interpret("oversized cotton t-shirt under ₹1500"), user_id=user_id)
    assert set(run.outcomes) == {"fashion"} and BEHAVIOURS["electronics"].calls == 0


def test_cancellation_stops_the_search(user_id):
    add_retailer("slow", behaviour=Behaviour(pages=[LAPTOPS], delay=3))
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    t0 = time.monotonic()
    run = DiscoverySearch(settings=settings()).run(interpret(LAPTOP_Q), user_id=user_id, cancel=cancel)
    assert time.monotonic() - t0 < 2.0 and run.outcomes["slow"].status == "cancelled"


def test_pagination_respects_the_page_cap(user_id):
    pages = [[laptop(f"p{i}-{j}", f"RTX 4060 laptop {i}-{j}", 80000) for j in range(3)] for i in range(5)]
    add_retailer("paged", behaviour=Behaviour(pages=pages))
    run = DiscoverySearch(settings=settings(discovery_max_pages=2)).run(interpret(LAPTOP_Q), user_id=user_id)
    assert BEHAVIOURS["paged"].calls == 2 and run.outcomes["paged"].pages == 2 and len(run.listing_ids) == 6


# ------------------------------------------------------------------ cache

def test_fresh_cache_is_served_without_calling_the_retailer(user_id):
    add_retailer("r", behaviour=Behaviour(pages=[LAPTOPS]))
    s = DiscoverySearch(settings=settings())
    first = s.run(interpret(LAPTOP_Q), user_id=user_id)
    second = s.run(interpret(LAPTOP_Q), user_id=user_id)
    assert BEHAVIOURS["r"].calls == 1
    assert second.outcomes["r"].cache == "fresh" and set(second.listing_ids) == set(first.listing_ids)


def test_stale_cache_is_served_labelled_and_revalidated_in_the_background(user_id):
    add_retailer("r", behaviour=Behaviour(pages=[LAPTOPS]))
    s = DiscoverySearch(settings=settings())
    s.run(interpret(LAPTOP_Q), user_id=user_id)
    with SessionLocal() as db:
        db.execute(text("UPDATE query_cache SET fresh_until = now() - interval '1 minute'"))
        db.commit()
    run = s.run(interpret(LAPTOP_Q), user_id=user_id)
    assert BEHAVIOURS["r"].calls == 1                       # served from cache, not refetched inline
    assert run.outcomes["r"].cache == "stale" and run.outcomes["r"].revalidation_queued
    with SessionLocal() as db:
        job = db.execute(select(Job).where(Job.job_type == "discovery_revalidate_query")).scalar_one()
    # The durable handler refreshes the page.
    from app.jobs.handlers import handle_discovery_revalidate_query
    from app.jobs.queue import Lease
    lease = Lease(job_id=job.id, job_type=job.job_type, payload=job.payload, user_id=job.user_id, attempt=1, max_attempts=3,
                  worker_id="test")
    result = handle_discovery_revalidate_query(lease, SessionLocal)
    assert result["listings"] == 3 and BEHAVIOURS["r"].calls == 2
    with SessionLocal() as db:
        assert db.execute(text("SELECT bool_and(fresh_until > now()) FROM query_cache")).scalar_one()


def test_failures_are_negatively_cached_and_reported(user_id):
    add_retailer("down", behaviour=Behaviour(fail=ConnectorErrorKind.UNAVAILABLE))
    s = DiscoverySearch(settings=settings())
    s.run(interpret(LAPTOP_Q), user_id=user_id)
    run = s.run(interpret(LAPTOP_Q), user_id=user_id)
    assert BEHAVIOURS["down"].calls == 1
    assert run.outcomes["down"].status == "failed" and "failed recently" in run.outcomes["down"].detail


# ------------------------------------------------------------------ persistence

def test_repeated_searches_do_not_duplicate_listings_or_history(user_id):
    add_retailer("r", behaviour=Behaviour(pages=[LAPTOPS]))
    s = DiscoverySearch(settings=settings(discovery_cache_fresh_seconds=0, discovery_cache_stale_seconds=0))
    s.run(interpret(LAPTOP_Q), user_id=user_id)
    listings, observations = count(Listing), count(PriceObservation)
    s.run(interpret(LAPTOP_Q), user_id=user_id)
    assert BEHAVIOURS["r"].calls == 2
    assert (count(Listing), count(PriceObservation)) == (listings, observations)


def test_a_price_change_appends_exactly_one_observation(user_id):
    b = Behaviour(pages=[[laptop("x", "RTX 4060 laptop 16GB RAM", 85000)]])
    add_retailer("r", behaviour=b)
    s = DiscoverySearch(settings=settings(discovery_cache_fresh_seconds=0, discovery_cache_stale_seconds=0))
    s.run(interpret(LAPTOP_Q), user_id=user_id)
    b.pages = [[laptop("x", "RTX 4060 laptop 16GB RAM", 82000)]]
    s.run(interpret(LAPTOP_Q), user_id=user_id)
    with SessionLocal() as db:
        prices = db.execute(select(PriceObservation.price).order_by(PriceObservation.observed_at)).scalars().all()
    assert prices == [Decimal("85000.00"), Decimal("82000.00")] and count(Listing) == 1


def test_concurrent_identical_searches_store_each_listing_once(user_id):
    add_retailer("r", behaviour=Behaviour(pages=[LAPTOPS]))
    s = DiscoverySearch(settings=settings(discovery_cache_fresh_seconds=0, discovery_cache_stale_seconds=0))
    errors = []

    def go():
        try:
            s.run(interpret(LAPTOP_Q), user_id=user_id)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in threads]
    [t.join(20) for t in threads]
    assert errors == []
    assert count(Listing) == 3


def test_variant_ids_are_stable_so_price_history_survives_re_ingest(user_id):
    b = Behaviour(pages=[[tee("t", "Oversized cotton tee", 999)]])
    add_retailer("r", categories=["apparel"], behaviour=b)
    s = DiscoverySearch(settings=settings(discovery_cache_fresh_seconds=0, discovery_cache_stale_seconds=0))
    q = interpret("oversized cotton t-shirt under ₹1500")
    s.run(q, user_id=user_id)
    with SessionLocal() as db:
        before = set(db.execute(text("SELECT id FROM listing_variants")).scalars())
    b.pages = [[tee("t", "Oversized cotton tee", 899)]]
    s.run(q, user_id=user_id)
    with SessionLocal() as db:
        after = set(db.execute(text("SELECT id FROM listing_variants")).scalars())
        per_variant = db.execute(text("SELECT count(*) FROM price_observations GROUP BY variant_id")).scalars().all()
    assert before == after and per_variant == [2, 2]


# ------------------------------------------------------------------ ranking via the API

@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


def wait_done(client, sid, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        body = client.get(f"/discover/search/{sid}").json()
        if body["session"]["status"] in ("done", "failed"):
            return body
        time.sleep(0.1)
    raise AssertionError("search did not finish")


def test_api_search_ranks_matches_first_and_never_shows_contradicting_specs(client):
    add_retailer("a", behaviour=Behaviour(pages=[LAPTOPS]))
    resp = client.post("/discover/search", json={"query": LAPTOP_Q})
    assert resp.status_code == 202
    body = wait_done(client, resp.json()["session_id"])
    titles = [r["title"] for r in body["results"]]
    statuses = [r["ranking"]["status"] for r in body["results"]]
    assert not any("RTX 4050" in t for t in titles)              # contradicts the hard GPU constraint
    assert body["excluded_reasons"].get("gpu_model") == 1
    assert statuses == sorted(statuses, key=lambda s: {"match": 0, "partial": 1}[s])
    assert titles[0].startswith("ASUS TUF")                       # the only full match
    victus = next(r for r in body["results"] if "Victus" in r["title"])
    assert victus["ranking"]["status"] == "partial" and "RAM not stated" in victus["ranking"]["drawbacks"]
    assert body["comparison_attributes"][:3] == ["cpu_family", "processor", "gpu_model"]
    assert body["session"]["summary"]["retailers"][0]["status"] == "ok"


def test_api_sse_streams_progress_and_resumes(client):
    add_retailer("a", behaviour=Behaviour(pages=[LAPTOPS]))
    sid = client.post("/discover/search", json={"query": LAPTOP_Q}).json()["session_id"]
    wait_done(client, sid)
    def read(headers=None):
        seen = []
        with client.stream("GET", f"/discover/search/{sid}/events", headers=headers or {}) as r:
            for line in r.iter_lines():
                if line.startswith("event: "):
                    seen.append(line[7:])
                if line.startswith("id: "):
                    last = line[4:]
        return seen, last
    seen, last = read()
    assert seen[0] == "retailer" and "results" in seen and seen[-1] == "done"
    resumed, _ = read({"Last-Event-ID": str(int(last) - 1)})
    assert resumed == ["done"]


def test_api_sessions_shortlist_and_listing_detail(client):
    add_retailer("a", behaviour=Behaviour(pages=[LAPTOPS]))
    sid = client.post("/discover/search", json={"query": LAPTOP_Q}).json()["session_id"]
    body = wait_done(client, sid)
    lid = body["results"][0]["id"]
    assert client.post("/discover/shortlist", json={"listing_id": lid, "session_id": sid}).status_code == 201
    assert client.post("/discover/shortlist", json={"listing_id": lid}).status_code == 409
    assert [i["listing"]["id"] for i in client.get("/discover/shortlist").json()["items"]] == [lid]
    detail = client.get(f"/discover/listings/{lid}").json()
    assert detail["price_history"] and any(o["attribute"] == "gpu_model" and o["method"] == "text" for o in detail["observations"])
    assert client.get("/discover/sessions").json()["sessions"][0]["id"] == sid
    # editing the query re-runs the same session and keeps the previous version
    edited = body["query"]
    edited["constraints"] = [c for c in edited["constraints"] if c["attribute"] != "ram_gb"]
    again = client.post("/discover/search", json={"structured": edited, "session_id": sid})
    assert again.json()["session_id"] == sid
    assert wait_done(client, sid)["session"]["versions"] == 1
    assert client.delete(f"/discover/shortlist/{lid}").status_code == 204


def test_api_search_requires_a_query(client):
    assert client.post("/discover/search", json={}).status_code == 422
    assert client.post("/discover/search", json={"query": "x" * 600}).status_code == 422
