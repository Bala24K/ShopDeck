"""
Entity resolution and scheduled revalidation (test database, fixture
connector).
"""
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app.database.session import SessionLocal
from app.discovery.connectors import registry as connector_registry
from app.discovery.connectors.base import ConnectorErrorKind, RawVariant
from app.discovery.extraction import extract_listing
from app.discovery.matching import match_listings
from app.discovery.persistence import upsert_listings, utcnow
from app.discovery.search import ensure_categories
from app.models.discovery import Listing, MatchDecision, PriceObservation, Retailer, ShortlistItem
from app.models.job import Job
from app.parsers.base import ParsedAvailability
from app.services.current_user import get_or_create_default_user
from tests.discovery_fakes import BEHAVIOURS, Behaviour, FixtureConnector, laptop, tee

pytestmark = pytest.mark.db
LAPTOP = "electronics.computers.laptop"


@pytest.fixture(autouse=True)
def fixture_connector():
    connector_registry.register(FixtureConnector)
    BEHAVIOURS.clear()
    yield
    connector_registry.unregister("test_fixture")
    BEHAVIOURS.clear()


def retailer(db, key, behaviour=None):
    BEHAVIOURS[key] = behaviour or Behaviour()
    r = Retailer(key=key, name=key, connector_type="test_fixture", base_url=f"https://{key}.invalid", region="IN",
                 currency="INR", categories=[], status="live")
    db.add(r)
    db.flush()
    return r


def store(db, r, raw, category=LAPTOP):
    (lid,) = upsert_listings(db, retailer_id=r.id, items=[(raw, extract_listing(raw, category))])
    db.flush()
    return db.get(Listing, lid)


def decision(db, a, b):
    left, right = sorted([a.id, b.id])
    return db.execute(select(MatchDecision).where(MatchDecision.left_listing_id == left,
                                                  MatchDecision.right_listing_id == right)).scalar_one_or_none()


@pytest.fixture
def db():
    with SessionLocal() as s:
        ensure_categories(s)
        yield s


# ------------------------------------------------------------------ matching

def test_same_gtin_across_retailers_is_one_canonical_product(db):
    a_r, b_r = retailer(db, "a"), retailer(db, "b")
    a = store(db, a_r, laptop("x", "ASUS TUF F15 RTX 4060 16GB DDR5 512GB SSD", 84990, brand="ASUS", identifiers={"gtin": "4711387000000"}))
    b = store(db, b_r, laptop("y", "Asus TUF Gaming F15 FX507 (RTX 4060, 16GB RAM)", 82990, brand="Asus", identifiers={"gtin": "4711387000000"}))
    match_listings(db, [a.id])
    db.commit()
    d = decision(db, a, b)
    assert d.outcome == "same_product" and d.status == "accepted" and d.signals["gtin"] == "4711387000000"
    db.refresh(a), db.refresh(b)
    assert a.canonical_product_id and a.canonical_product_id == b.canonical_product_id


def test_different_configurations_are_never_merged_even_with_similar_titles(db):
    r = retailer(db, "a")
    a = store(db, r, laptop("16", "ASUS TUF Gaming F15 RTX 4060 16GB DDR5 512GB SSD", 84990, brand="ASUS"))
    b = store(db, r, laptop("32", "ASUS TUF Gaming F15 RTX 4060 32GB DDR5 512GB SSD", 94990, brand="ASUS"))
    match_listings(db, [a.id])
    d = decision(db, a, b)
    assert d.outcome == "similar" and d.signals["identity_conflicts"]["ram_gb"] == [16.0, 32.0]
    db.refresh(a), db.refresh(b)
    assert a.canonical_product_id is None and b.canonical_product_id is None


def test_different_brands_are_only_similar(db):
    r = retailer(db, "a")
    a = store(db, r, laptop("p", "Gaming laptop RTX 4060 16GB DDR5 512GB SSD", 80000, brand="Acer"))
    b = store(db, r, laptop("q", "Gaming laptop RTX 4060 16GB DDR5 512GB SSD", 80000, brand="Lenovo"))
    match_listings(db, [a.id])
    assert decision(db, a, b).outcome == "similar"


def test_matching_identity_without_identifiers_is_only_proposed_until_a_person_accepts(db):
    from app.discovery.matching import correct
    a_r, b_r = retailer(db, "a"), retailer(db, "b")
    title = "ASUS TUF F15 Core i7 RTX 4060 16GB DDR5 512GB SSD 15.6\" 144Hz"
    a = store(db, a_r, laptop("x", title, 84990, brand="ASUS"))
    b = store(db, b_r, laptop("y", title.replace("F15", "F15 2024"), 83990, brand="ASUS"))
    a.attrs = {**a.attrs, "cpu_family": {"v": "intel_core_i7", "verified": True}}
    b.attrs = {**b.attrs, "cpu_family": {"v": "intel_core_i7", "verified": True}}
    db.flush()
    match_listings(db, [a.id])
    d = decision(db, a, b)
    assert (d.outcome, d.status) == ("same_product", "proposed")
    assert a.canonical_product_id is None                        # proposed never links
    user = get_or_create_default_user(db)
    correct(db, d, outcome="same_product", accept=True, user_id=user.id)
    db.commit()
    db.refresh(a), db.refresh(b)
    assert a.canonical_product_id == b.canonical_product_id is not None
    match_listings(db, [a.id])                                   # the system never overrides a person
    assert decision(db, a, b).decided_by.startswith("user:")
    correct(db, d, outcome="unrelated", accept=False, user_id=user.id)
    db.commit()
    db.refresh(a), db.refresh(b)
    assert a.canonical_product_id != b.canonical_product_id     # the pair is split (the right-hand listing is unlinked)


def test_colour_variants_are_proposed_as_variants(db):
    r1, r2 = retailer(db, "a"), retailer(db, "b")
    a = store(db, r1, tee("t1", "Nobero Oversized Cotton T-Shirt Black", 699), "apparel.tops.tshirt")
    b = store(db, r2, tee("t2", "Nobero Oversized Cotton T-Shirt Navy", 699), "apparel.tops.tshirt")
    for l, colour in ((a, "black"), (b, "navy")):
        l.brand = "Nobero"
        l.attrs = {**l.attrs, "colour": {"v": colour, "verified": True}}
    db.flush()
    match_listings(db, [a.id])
    d = decision(db, a, b)
    assert d.outcome == "variant" and d.status == "proposed" and d.signals["variant_differs"]["colour"] == ["black", "navy"]


def test_match_correction_api(db):
    from fastapi.testclient import TestClient
    from app.main import app

    r1, r2 = retailer(db, "a"), retailer(db, "b")
    a = store(db, r1, laptop("x", "Acer Nitro V RTX 4050 16GB DDR5 512GB SSD", 72990, brand="Acer"))
    b = store(db, r2, laptop("y", "Acer Nitro V 15 RTX 4050 16GB DDR5 512GB SSD", 71990, brand="Acer"))
    a.attrs = {**a.attrs, "cpu_family": {"v": "intel_core_i5", "verified": True}, "display_inches": {"v": 15.6, "verified": True}}
    b.attrs = {**b.attrs, "cpu_family": {"v": "intel_core_i5", "verified": True}, "display_inches": {"v": 15.6, "verified": True}}
    db.flush()
    match_listings(db, [a.id])
    db.commit()
    client = TestClient(app)
    (m,) = client.get(f"/discover/listings/{a.id}/matches").json()["matches"]
    assert m["status"] == "proposed" and m["decided_by"] == "system"
    resp = client.post(f"/discover/matches/{m['id']}", json={"outcome": "same_product", "accept": True})
    assert resp.status_code == 200 and resp.json()["status"] == "accepted"
    assert client.post(f"/discover/matches/{m['id']}", json={"outcome": "maybe"}).status_code == 422


def test_concurrent_matchers_on_overlapping_listings_do_not_deadlock(db):
    """Regression (found by bench/discovery_bench.py): concurrent searches
    upserted match decisions in different orders and deadlocked."""
    import threading

    r = retailer(db, "a")
    ids = [store(db, r, laptop(f"m{i}", f"ASUS TUF Gaming F15 RTX 4060 {16 + (i % 2) * 16}GB DDR5 512GB SSD v{i}", 80000, brand="ASUS")).id
           for i in range(12)]
    db.commit()
    errors = []

    def run(order):
        try:
            with SessionLocal() as s:
                match_listings(s, order)
                s.commit()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(ids if k % 2 else list(reversed(ids)),)) for k in range(6)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert errors == []
    assert db.execute(text("SELECT count(*) FROM match_decisions")).scalar_one() > 0


def test_search_queues_matching_as_a_durable_job(db):
    from app.discovery.query import interpret
    from app.discovery.search import DiscoverySearch
    from app.jobs.worker import Worker

    BEHAVIOURS["a"] = Behaviour(pages=[[laptop("x", "ASUS TUF F15 RTX 4060 16GB", 80000, brand="ASUS", identifiers={"gtin": "111"}),
                                        laptop("y", "Asus TUF Gaming F15 RTX 4060 16GB RAM", 81000, brand="ASUS", identifiers={"gtin": "111"})]])
    db.add(Retailer(key="a", name="a", connector_type="test_fixture", base_url="https://a.invalid", region="IN", currency="INR",
                    categories=[], status="live"))
    db.commit()
    user = get_or_create_default_user(db)
    DiscoverySearch().run(interpret("RTX 4060 laptop under 90000 rupees"), user_id=user.id)
    assert db.execute(text("SELECT count(*) FROM match_decisions")).scalar_one() == 0     # not done inline
    assert Worker(poll_interval=0).drain() >= 1
    linked = db.execute(text("SELECT count(DISTINCT canonical_product_id) FROM listings WHERE canonical_product_id IS NOT NULL")).scalar_one()
    assert linked == 1


# ------------------------------------------------------------------ revalidation

def test_due_listings_follow_relevance_tiers(db):
    from app.discovery.revalidation import due_listing_ids

    r = retailer(db, "a")
    short = store(db, r, laptop("s", "RTX 4060 laptop shortlisted", 80000))
    other = store(db, r, laptop("o", "RTX 4060 laptop other", 80000))
    user = get_or_create_default_user(db)
    db.add(ShortlistItem(user_id=user.id, listing_id=short.id))
    seven_hours_ago = utcnow() - timedelta(hours=7)
    db.execute(text("UPDATE listings SET last_checked_at = :t"), {"t": seven_hours_ago})
    db.commit()
    assert due_listing_ids(db) == [short.id]                  # shortlisted: 6 h; others: 7 days
    db.execute(text("UPDATE listings SET last_checked_at = :t WHERE id = :id"), {"t": utcnow() - timedelta(days=8), "id": other.id})
    db.commit()
    assert set(due_listing_ids(db)) == {short.id, other.id}


def _make_due(db):
    db.execute(text("UPDATE listings SET last_checked_at = now() - interval '30 days'"))
    db.commit()


def test_revalidation_records_changes_marks_gone_and_keeps_history(db):
    from app.discovery.revalidation import run_tick

    b = Behaviour(offers={})
    r = retailer(db, "a", b)
    changed = store(db, r, laptop("c", "RTX 4060 laptop c", 80000))
    same = store(db, r, laptop("s", "RTX 4060 laptop s", 70000))
    gone = store(db, r, laptop("g", "RTX 4060 laptop g", 60000))
    db.commit()
    b.offers = {"c": [RawVariant("c", price=Decimal("76000"), currency="INR", availability=ParsedAvailability.IN_STOCK)],
                "s": [RawVariant("s", price=Decimal("70000"), currency="INR", availability=ParsedAvailability.IN_STOCK)]}
    b.gone = {"g"}
    _make_due(db)
    stats = run_tick(SessionLocal)
    assert stats["checked"] == 2 and stats["gone"] == 1
    db.expire_all()
    assert db.get(Listing, changed.id).price_min == Decimal("76000.00")
    assert db.get(Listing, gone.id).gone_at is not None
    history = db.execute(text("SELECT count(*) FROM price_observations WHERE listing_id = :id"), {"id": gone.id}).scalar_one()
    assert history >= 1                                         # removed listings keep their history
    # A second tick with nothing due writes nothing.
    before = db.execute(text("SELECT count(*) FROM price_observations")).scalar_one()
    assert run_tick(SessionLocal)["checked"] == 0
    assert db.execute(text("SELECT count(*) FROM price_observations")).scalar_one() == before


def test_rate_limited_revalidation_leaves_listings_due(db):
    from app.discovery.revalidation import due_listing_ids, run_tick

    r = retailer(db, "a", Behaviour(offers={}, offers_fail=ConnectorErrorKind.RATE_LIMITED))
    l = store(db, r, laptop("x", "RTX 4060 laptop", 80000))
    db.commit()
    _make_due(db)
    assert run_tick(SessionLocal)["failed"] == 1
    assert due_listing_ids(db) == [l.id]


def test_the_worker_runs_a_tick_and_schedules_the_next_one(db):
    from app.discovery.revalidation import JOB_TYPE, ensure_scheduled
    from app.jobs.worker import Worker

    retailer(db, "a", Behaviour(offers={}))
    db.commit()
    user = get_or_create_default_user(db)
    assert ensure_scheduled(db, user.id) is True
    assert ensure_scheduled(db, user.id) is False                 # idempotent
    assert Worker(poll_interval=0).drain() == 1
    db.expire_all()
    jobs = db.execute(select(Job).where(Job.job_type == JOB_TYPE).order_by(Job.created_at)).scalars().all()
    assert [j.status for j in jobs] == ["completed", "pending"]
    later = db.execute(text("SELECT run_after > timezone('utc', now()) + interval '30 minutes' FROM jobs WHERE id = :id"),
                       {"id": jobs[1].id}).scalar_one()
    assert later
