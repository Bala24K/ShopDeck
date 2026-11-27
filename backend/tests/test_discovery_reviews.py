"""
Review intelligence and evidence-driven ranking: theme extraction with
negation, quote validation, duplicate/burst flags, pooled evidence, and
that quality is never scored without evidence.
"""
from datetime import datetime, timedelta

import httpx
import pytest
import respx
from sqlalchemy import select, text

from app.database.session import SessionLocal
from app.discovery.categories import get_registry
from app.discovery.connectors import registry as connector_registry
from app.discovery.connectors.base import RawReview, RetailerConfig
from app.discovery.connectors.shopify import reviews_from_jsonld
from app.discovery.extraction import extract_listing
from app.discovery.persistence import upsert_listings
from app.discovery.query import interpret
from app.discovery.ranking import rank
from app.discovery.reviews import evidence_for, extract_themes, find_mentions, ingest_reviews, validate_quote
from app.discovery.search import DiscoverySearch, ensure_categories
from app.models.discovery import Listing, Retailer, Review, ReviewEvidence
from app.models.job import Job
from tests.discovery_fakes import BEHAVIOURS, Behaviour, FixtureConnector, tee

TSHIRT = "apparel.tops.tshirt"


def theme(key, category=TSHIRT):
    return next(t for t in get_registry().get(category).review_themes if t.key == key)


# ---------------------------------------------------------------- unit

def test_mentions_handle_negation_and_longest_phrase():
    assert find_mentions("Lovely tee, no shrinkage after many washes.", theme("shrinkage"))[0][0] == "positive"
    assert find_mentions("It shrank after one wash.", theme("shrinkage"))[0][0] == "negative"
    assert find_mentions("The stitching is not good stitching at all", theme("stitching"))[0][0] == "negative"
    comfort = theme("comfort", "footwear.athletic.running_shoes")
    assert [p for p, _, _ in find_mentions("Very comfortable. Not comfortable for long runs though.", comfort)] == ["positive", "negative"]


def test_quotes_must_be_exact_substrings():
    body = "Great fabric. Stitching came off after a month."
    assert validate_quote(body, "Stitching came off after a month.", 14, len(body))
    assert not validate_quote(body, "Stitching came off after a week.", 14, len(body))   # paraphrase rejected
    assert not validate_quote(body, "Great fabric.", 1, 14)                              # wrong offsets rejected


def test_jsonld_reviews_are_parsed_from_product_pages():
    page = """<html><script type="application/ld+json">{"@context":"https://schema.org","@type":"Product","name":"Tee",
      "review":[{"@type":"Review","author":{"@type":"Person","name":"Asha"},"datePublished":"2026-05-01",
      "reviewBody":"Good stitching, no shrinkage.","reviewRating":{"ratingValue":"4","bestRating":"5"}},
      {"@type":"Review","reviewBody":"","author":"x"}]}</script></html>"""
    (r,) = reviews_from_jsonld(page, page_url="https://tees.example/products/tee")
    assert r.body == "Good stitching, no shrinkage." and r.rating == 4.0 and r.author == "Asha"
    assert r.reviewed_at == datetime(2026, 5, 1) and r.url == "https://tees.example/products/tee"


@respx.mock
def test_shopify_get_reviews_reads_the_product_page():
    respx.get("https://tees.example/products/tee").mock(return_value=httpx.Response(200, text=
        '<script type="application/ld+json">{"@type":"Product","review":{"reviewBody":"Soft fabric","author":"A"}}</script>'))
    c = connector_registry.build(RetailerConfig(id="r", key="s", name="s", connector_type="shopify", base_url="https://tees.example", status="live"))
    from app.discovery.connectors.base import RawListing
    (r,) = c.get_reviews(RawListing("1", "Tee", "https://tees.example/products/tee"))
    assert r.body == "Soft fabric" and c.capabilities().reviews


# ---------------------------------------------------------------- DB

pytestmark_db = pytest.mark.db


@pytest.fixture
def setup():
    connector_registry.register(FixtureConnector)
    BEHAVIOURS.clear()
    with SessionLocal() as db:
        ensure_categories(db)
        r = Retailer(key="tees", name="Tees", connector_type="test_fixture", base_url="https://tees.invalid", region="IN",
                     currency="INR", categories=["apparel"], status="live")
        db.add(r)
        db.commit()
        yield db, r
    connector_registry.unregister("test_fixture")
    BEHAVIOURS.clear()


def _listing(db, r, sid, title, price=999):
    raw = tee(sid, title, price)
    (lid,) = upsert_listings(db, retailer_id=r.id, items=[(raw, extract_listing(raw, TSHIRT))])
    db.flush()
    return db.get(Listing, lid)


def _reviews(*bodies, start=datetime(2026, 1, 1), spacing=timedelta(days=3)):
    return [RawReview(source_review_id=f"r{i}", body=b, rating=4, author=f"user{i}", reviewed_at=start + i * spacing)
            for i, b in enumerate(bodies)]


@pytest.mark.db
def test_duplicate_and_cross_product_reviews_are_flagged_and_excluded(setup):
    db, r = setup
    a = _listing(db, r, "a", "Oversized cotton tee A")
    b = _listing(db, r, "b", "Relaxed linen tee B")
    copied = "This is a really long review praising the stitching which is excellent and well stitched overall."
    ingest_reviews(db, a, _reviews(copied, "Good stitching", "Good stitching"))
    ingest_reviews(db, b, _reviews(copied))
    db.commit()
    flags = {rv.source_review_id + rv.listing_id.hex[:4]: rv.flags for rv in db.execute(select(Review)).scalars()}
    assert ["duplicate_text"] in flags.values()
    assert any("cross_product_duplicate" in f for f in flags.values())


@pytest.mark.db
def test_bursts_are_flagged(setup):
    db, r = setup
    a = _listing(db, r, "a", "Oversized cotton tee")
    burst = _reviews(*[f"Amazing tee number {i}" for i in range(7)], start=datetime(2026, 3, 1), spacing=timedelta(minutes=30))
    normal = [RawReview(source_review_id=f"n{i}", body=f"Fine tee {i}", reviewed_at=datetime(2025, 1, 1) + timedelta(days=30 * i)) for i in range(3)]
    ingest_reviews(db, a, burst + normal)
    db.commit()
    flagged = db.execute(text("SELECT count(*) FROM reviews WHERE 'burst' = ANY(flags)")).scalar_one()
    assert flagged == 7


@pytest.mark.db
def test_quality_is_ranked_from_evidence_and_shows_drawbacks(setup):
    db, r = setup
    good = _listing(db, r, "good", "Oversized cotton tee classic")
    bad = _listing(db, r, "bad", "Oversized cotton tee basic")
    none = _listing(db, r, "none", "Oversized cotton tee plain")
    ingest_reviews(db, good, _reviews("Good stitching and no shrinkage.", "Well stitched, colour stays after washes.", "Sturdy seams."))
    ingest_reviews(db, bad, _reviews("Stitching came off in a week.", "It shrank after one wash.", "Faded quickly. Loose threads everywhere."))
    for l in (good, bad, none):
        extract_themes(db, l)
    db.commit()
    evidence_rows = db.execute(select(ReviewEvidence)).scalars().all()
    bodies = {rv.id: rv.body for rv in db.execute(select(Review)).scalars()}
    assert evidence_rows and all(validate_quote(bodies[e.review_id], e.quote, e.quote_start, e.quote_end) for e in evidence_rows)

    sq = interpret("durable oversized cotton t-shirt under ₹1500")
    ev = evidence_for(db, [good.id, bad.id, none.id], sq)
    assert ev[good.id]["durability"].score > 0.7 and ev[bad.id]["durability"].score < 0.3
    assert none.id not in ev                                   # no reviews -> no evidence entry, not a zero
    ranked, _ = rank([good, bad, none], sq, evidence=ev)
    order = [x.listing.source_product_id for x in ranked]
    assert order.index("good") < order.index("bad")
    by = {x.listing.source_product_id: x for x in ranked}
    assert by["none"].components["evidence"] is None and "no durability evidence" in by["none"].drawbacks
    assert any("stitching problems" in d for d in by["bad"].drawbacks)
    q = by["good"].evidence["durability"].themes["stitching"]["quotes"][0]
    assert q["text"] in bodies.values() or any(q["text"] in b for b in bodies.values())


@pytest.mark.db
def test_evidence_is_pooled_across_listings_of_the_same_product(setup):
    db, r = setup
    from app.discovery.matching import link
    a = _listing(db, r, "a", "Oversized cotton tee X")
    b = _listing(db, r, "b", "Oversized cotton tee X (pack)")
    ingest_reviews(db, b, _reviews("Good stitching.", "Well stitched."))
    extract_themes(db, b)
    link(db, a, b)
    db.commit()
    ev = evidence_for(db, [a.id], interpret("durable oversized cotton tee"))
    assert ev[a.id]["durability"].sample == 2 and ev[a.id]["durability"].positive == 2


@pytest.mark.db
def test_search_with_quality_wishes_queues_review_fetches_and_the_handler_ingests(setup):
    db, r = setup
    from app.jobs.worker import Worker
    from app.services.current_user import get_or_create_default_user

    BEHAVIOURS["tees"] = Behaviour(pages=[[tee("t1", "Oversized cotton tee", 899)]],
                                   reviews={"t1": _reviews("Good stitching, no shrinkage.")})
    user = get_or_create_default_user(db)
    DiscoverySearch().run(interpret("durable oversized cotton t-shirt under ₹1500"), user_id=user.id)
    assert db.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'discovery_fetch_reviews'")).scalar_one() == 1
    assert Worker(poll_interval=0).drain() >= 1
    assert db.execute(text("SELECT count(*) FROM reviews")).scalar_one() == 1
    assert db.execute(text("SELECT count(*) FROM review_evidence")).scalar_one() >= 2
    # A search without quality words queues nothing more.
    DiscoverySearch(settings=DiscoverySearch().settings.model_copy(update={"discovery_cache_fresh_seconds": 0, "discovery_cache_stale_seconds": 0})).run(
        interpret("oversized cotton t-shirt under ₹1500"), user_id=user.id)
    assert db.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'discovery_fetch_reviews'")).scalar_one() == 1
