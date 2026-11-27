"""
Discovery tables against the isolated test database: migration round trip,
category sync, constraints, cascades, and that history survives listing
removal.
"""
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.database.session import SessionLocal
from app.discovery.categories import CategoryRegistry, get_registry, sync_categories
from app.models.discovery import (
    Category, Listing, ListingVariant, MatchDecision, PriceObservation, Retailer, ShortlistItem,
)

pytestmark = pytest.mark.db

NEW_TABLES = {
    "categories", "retailers", "canonical_products", "listings", "listing_variants", "attribute_observations",
    "price_observations", "reviews", "review_evidence", "match_decisions", "query_cache", "research_sessions",
    "shortlist_items",
}


def _retailer(s, key="test:shop"):
    r = Retailer(key=key, name="Test shop", connector_type="shopify", base_url="https://shop.example", status="live")
    s.add(r)
    s.flush()
    return r


def _listing(s, retailer, source_id="p1", **kw):
    l = Listing(retailer_id=retailer.id, source_product_id=source_id, title=kw.pop("title", "Tee"), url="https://shop.example/p", **kw)
    s.add(l)
    s.flush()
    return l


def test_migration_creates_and_drops_the_discovery_tables(migration_runner):
    try:
        tables = set(inspect(migration_runner.engine).get_table_names())
        assert NEW_TABLES <= tables
        migration_runner.downgrade("e7a9c1d3f5b6")
        tables = set(inspect(migration_runner.engine).get_table_names())
        assert not NEW_TABLES & tables and "products" in tables   # deck untouched
    finally:
        migration_runner.upgrade("head")
    assert NEW_TABLES <= set(inspect(migration_runner.engine).get_table_names())


def test_sync_categories_mirrors_the_registry_and_is_idempotent():
    with SessionLocal() as s:
        assert sync_categories(s) == len(get_registry().all())
        assert sync_categories(s) == 0
        row = s.get(Category, "electronics.computers.laptop")
        assert row.version == 1 and "ram_gb" in {a["key"] for a in row.schema["attributes"]}


def test_sync_refuses_an_edited_schema_without_a_version_bump():
    with SessionLocal() as s:
        sync_categories(s)
        specs = get_registry().all()
        edited = [type(c)(**{**c.__dict__, "label": c.label + " (edited)"}) if c.key == "apparel" else c for c in specs]
        with pytest.raises(ValueError, match="without a version bump"):
            sync_categories(s, CategoryRegistry(edited))
        s.rollback()
        bumped = [type(c)(**{**c.__dict__, "label": c.label + " (edited)", "version": 2}) if c.key == "apparel" else c for c in specs]
        assert sync_categories(s, CategoryRegistry(bumped)) >= 1


def test_listing_identity_is_unique_per_retailer():
    with SessionLocal() as s:
        r1, r2 = _retailer(s, "a"), _retailer(s, "b")
        _listing(s, r1, "same")
        _listing(s, r2, "same")              # same source id at another retailer is fine
        s.commit()
        with pytest.raises(IntegrityError):
            _listing(s, r1, "same")   # rejected at flush


def test_match_pairs_are_ordered_and_unique():
    with SessionLocal() as s:
        r = _retailer(s)
        a, b = sorted([_listing(s, r, "x").id, _listing(s, r, "y").id])
        s.add(MatchDecision(left_listing_id=b, right_listing_id=a, outcome="same_product", status="proposed", confidence=0.9, decided_by="system:test"))
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()
        s.add(MatchDecision(left_listing_id=a, right_listing_id=b, outcome="maybe", status="proposed", confidence=0.9, decided_by="system:test"))
        with pytest.raises(IntegrityError):
            s.commit()


def test_shortlist_needs_a_target():
    with SessionLocal() as s:
        from app.services.current_user import get_or_create_default_user
        user = get_or_create_default_user(s)
        s.add(ShortlistItem(user_id=user.id))
        with pytest.raises(IntegrityError):
            s.commit()


def test_marking_a_listing_gone_keeps_its_price_history():
    with SessionLocal() as s:
        r = _retailer(s)
        l = _listing(s, r, "p", price_min=999)
        v = ListingVariant(listing_id=l.id, source_variant_id="v1", axes={"size": "M"}, price=999, currency="INR", availability="in_stock")
        s.add(v)
        s.flush()
        t0 = datetime.utcnow() - timedelta(days=2)
        s.add_all([
            PriceObservation(listing_id=l.id, variant_id=v.id, observed_at=t0, price=1299, currency="INR", availability="in_stock", source="search"),
            PriceObservation(listing_id=l.id, variant_id=v.id, price=999, currency="INR", availability="in_stock", source="revalidate"),
        ])
        l.gone_at = datetime.utcnow()
        s.commit()
        latest = s.execute(text(
            "SELECT price FROM price_observations WHERE listing_id = :l AND variant_id = :v ORDER BY observed_at DESC LIMIT 1"
        ), {"l": l.id, "v": v.id}).scalar_one()
        assert latest == 999
        assert s.execute(text("SELECT count(*) FROM price_observations WHERE listing_id = :l"), {"l": l.id}).scalar_one() == 2


def test_attribute_filter_uses_jsonb_containment():
    with SessionLocal() as s:
        sync_categories(s)
        r = _retailer(s)
        cat = "electronics.computers.laptop"
        _listing(s, r, "a", title="Gaming laptop RTX 4060", category_key=cat, attrs={"gpu_model": {"v": "rtx_4060", "verified": True}})
        _listing(s, r, "b", title="Gaming laptop RTX 4050", category_key=cat, attrs={"gpu_model": {"v": "rtx_4050", "verified": True}})
        s.commit()
        rows = s.execute(text(
            "SELECT source_product_id FROM listings WHERE attrs @> CAST(:f AS jsonb)"
        ), {"f": '{"gpu_model": {"v": "rtx_4060"}}'}).scalars().all()
        assert rows == ["a"]
        tsv = s.execute(text("SELECT source_product_id FROM listings WHERE search_tsv @@ plainto_tsquery('english', 'gaming laptop') ORDER BY 1")).scalars().all()
        assert tsv == ["a", "b"]


def test_deleting_a_retailer_cascades_to_its_listings():
    with SessionLocal() as s:
        r = _retailer(s)
        _listing(s, r, "p")
        s.commit()
        s.delete(r)
        s.commit()
        assert s.execute(text("SELECT count(*) FROM listings")).scalar_one() == 0
