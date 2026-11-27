"""
Failure-injection tests for crash-safe, completeness-aware store refresh.

Each scenario checks the same invariants:
  * the previously committed catalogue is intact (names/prices/activation),
  * product activation states are exactly what the outcome allows,
  * the StoreRefresh row is terminal and its result is accurate,
  * the store is out of the running statuses and its claim is released,
  * no connection is left in an aborted transaction and the caller's
    session is still usable,
  * nothing partial is reported as SUCCESS / READY.

Runs only against the isolated test database (see conftest.py).
"""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta

import httpx
import pytest
import respx
from sqlalchemy import text, update

from app.database.session import SessionLocal
from app.models.product import Product, Tag
from app.models.store import ConnectorType, RefreshResult, Store, StoreRefresh, StoreStatus
from app.models.user import User
from app.parsers import github_connector, shopify_connector
from app.parsers.base import (
    FetchIssue, FetchIssueKind, FetchResult, NormalizedProduct, NormalizedVariant, ParsedAvailability,
)
from app.services import store_service

pytestmark = pytest.mark.db

TERMINAL = {RefreshResult.SUCCESS, RefreshResult.PARTIAL, RefreshResult.FAILED, RefreshResult.SKIPPED}


@pytest.fixture(autouse=True, params=["bulk", "orm"])
def write_path(request):
    """Every scenario runs against both catalogue write paths: the set-based
    bulk path (default) and the original row-by-row ORM path. Set and
    restored directly (not via monkeypatch) because some tests call
    monkeypatch.undo() mid-test."""
    settings = store_service.settings
    previous = (settings.ingest_write_path, settings.ingest_batch_size)
    settings.ingest_write_path = request.param
    settings.ingest_batch_size = 1  # so "the Nth batch" == "the Nth product" for fault injection
    yield request.param
    settings.ingest_write_path, settings.ingest_batch_size = previous


# ---------------------------------------------------------------- helpers

def np_(sid, name=None, *, price=10.0, tags=("tag",), variants=(), availability=ParsedAvailability.IN_STOCK):
    return NormalizedProduct(
        source_id=str(sid), name=name or f"Product {sid}", price=price, currency="USD",
        product_url=f"https://shop.example/products/{sid}", availability=availability,
        tags=list(tags), variants=list(variants),
    )


def complete(products):
    return FetchResult(products=list(products), complete=True, pages_fetched=1)


class FakeConnector:
    def __init__(self, fetch):
        self._fetch = fetch

    def fetch_products(self, *, limit):
        return self._fetch() if callable(self._fetch) else self._fetch


def use_fetch(monkeypatch, fetch):
    monkeypatch.setattr(store_service, "build_connector", lambda *a, **k: FakeConnector(fetch))


@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def user(db):
    u = User(email=f"refresh-{uuid.uuid4()}@shopdeck.local")
    db.add(u)
    db.commit()
    return u


def make_store(db, user, *, connector_type=ConnectorType.SHOPIFY_JSON, url="https://shop.example", status=StoreStatus.PENDING):
    store = Store(user_id=user.id, name="Test store", url=url, domain=url.split("//")[1],
                  connector_type=connector_type, status=status)
    db.add(store)
    db.commit()
    return store


def refresh(db, store, user) -> StoreRefresh:
    return store_service.refresh_store(db, store_id=store.id, user_id=user.id)


def catalogue(db, store_id) -> dict[str, tuple]:
    """Fresh read of committed state: {source_id: (name, price, is_active)}."""
    db.expire_all()
    rows = db.query(Product).filter(Product.store_id == store_id).all()
    return {p.source_id: (p.name, float(p.price) if p.price is not None else None, p.is_active) for p in rows}


def seed(db, monkeypatch, store, user, n, *, name_prefix="v1") -> dict[str, tuple]:
    use_fetch(monkeypatch, complete(np_(i, f"{name_prefix}-{i}", price=10.0 + i) for i in range(n)))
    run = refresh(db, store, user)
    assert run.result == RefreshResult.SUCCESS, run.error_message
    return catalogue(db, store.id)


def assert_healthy(db, store, run, *, result, status):
    db.expire_all()
    db.execute(text("SELECT 1"))  # caller's session must still be usable
    aborted = db.execute(text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND state = 'idle in transaction (aborted)'"
    )).scalar_one()
    assert aborted == 0, "a connection was left in an aborted transaction"

    run = db.get(StoreRefresh, run.id)
    fresh_store = db.get(Store, store.id)
    assert run.result in TERMINAL and run.finished_at is not None
    assert run.result == result, f"expected {result}, got {run.result}: {run.error_message}"
    assert fresh_store.status == status, f"expected {status}, got {fresh_store.status}: {fresh_store.status_detail}"
    assert fresh_store.status not in store_service.RUNNING_STATUSES
    assert fresh_store.current_refresh_id is None
    if result != RefreshResult.SUCCESS:
        assert fresh_store.status != StoreStatus.READY, "a non-successful run must not report READY"
    assert fresh_store.product_count == db.query(Product).filter(
        Product.store_id == store.id, Product.is_active.is_(True)).count()
    return run, fresh_store


# ---------------------------------------------------------------- 1. complete success

def test_complete_refresh_applies_catalogue_and_delistings(db, user, monkeypatch):
    store = make_store(db, user)
    seed(db, monkeypatch, store, user, 3)

    use_fetch(monkeypatch, complete([np_(0, "v2-0", price=99.0), np_(1, "v2-1")]))  # product 2 delisted
    run = refresh(db, store, user)

    run, s = assert_healthy(db, store, run, result=RefreshResult.SUCCESS, status=StoreStatus.READY)
    cat = catalogue(db, store.id)
    assert cat["0"] == ("v2-0", 99.0, True)
    assert cat["1"][2] is True and cat["2"][2] is False
    assert run.fetch_complete is True and run.products_deactivated == 1 and run.products_updated == 2
    assert s.product_count == 2 and s.status_detail is None
    seen_by_run = {p.source_id for p in db.query(Product).filter(Product.last_seen_run_id == run.id)}
    assert seen_by_run == {"0", "1"}


# ---------------------------------------------------------------- 2. empty fetch

def test_empty_fetch_never_deactivates_existing_catalogue(db, user, monkeypatch):
    store = make_store(db, user)
    before = seed(db, monkeypatch, store, user, 5)

    use_fetch(monkeypatch, complete([]))
    run = refresh(db, store, user)

    run, s = assert_healthy(db, store, run, result=RefreshResult.PARTIAL, status=StoreStatus.DEGRADED)
    assert catalogue(db, store.id) == before
    assert run.products_deactivated == 0 and "zero products" in s.status_detail


def test_empty_fetch_for_a_new_store_is_a_valid_empty_catalogue(db, user, monkeypatch):
    store = make_store(db, user)
    use_fetch(monkeypatch, complete([]))
    run = refresh(db, store, user)
    assert_healthy(db, store, run, result=RefreshResult.SUCCESS, status=StoreStatus.READY)


# ---------------------------------------------------------------- 3. incomplete Shopify pagination

def _shopify_raw(pid, title, price):
    return {"id": pid, "handle": f"p{pid}", "title": title, "vendor": "Acme", "tags": [],
            "images": [], "variants": [{"id": pid, "price": str(price), "available": True, "title": "Default Title"}]}


def _serve_shopify(pages):
    def handler(request):
        value = pages.get(int(request.url.params["page"]), [])
        if isinstance(value, Exception):
            raise value
        if isinstance(value, int):
            return httpx.Response(value)
        return httpx.Response(200, json={"products": value})
    respx.get("https://shop.example/products.json").mock(side_effect=handler)


@pytest.mark.parametrize("page2_failure", [500, httpx.ConnectError("connection reset")], ids=["http-500", "transport-error"])
def test_incomplete_shopify_pagination_preserves_catalogue(db, user, monkeypatch, page2_failure):
    monkeypatch.setattr(shopify_connector, "PRODUCTS_PER_PAGE", 2)
    store = make_store(db, user)

    with respx.mock:
        _serve_shopify({1: [_shopify_raw(1, "A", 10), _shopify_raw(2, "B", 20)],
                        2: [_shopify_raw(3, "C", 30), _shopify_raw(4, "D", 40)], 3: []})
        assert refresh(db, store, user).result == RefreshResult.SUCCESS
    assert {sid for sid, (_, _, active) in catalogue(db, store.id).items() if active} == {"1", "2", "3", "4"}

    with respx.mock:
        _serve_shopify({1: [_shopify_raw(1, "A-new", 11), _shopify_raw(2, "B", 20)], 2: page2_failure})
        run = refresh(db, store, user)

    run, s = assert_healthy(db, store, run, result=RefreshResult.PARTIAL, status=StoreStatus.DEGRADED)
    cat = catalogue(db, store.id)
    assert all(active for (_, _, active) in cat.values()), "unfetched products 3 and 4 must stay active"
    assert cat["1"] == ("A-new", 11.0, True)  # fresh data for what *was* fetched is kept
    assert run.fetch_complete is False and run.products_deactivated == 0
    assert run.diagnostics["errors"][0]["kind"] in {"bad_status", "http_error"}
    assert s.product_count == 4


# ---------------------------------------------------------------- 4. GitHub rate limit mid-pagination

def _repo(rid):
    return {"id": rid, "name": f"r{rid}", "full_name": f"acme/r{rid}", "html_url": f"https://github.com/acme/r{rid}",
            "owner": {"login": "acme"}, "topics": []}


def _serve_github(pages):
    respx.get("https://api.github.com/users/acme").mock(return_value=httpx.Response(200, json={"type": "Organization"}))

    def handler(request):
        value = pages.get(int(request.url.params["page"]), [])
        return value if isinstance(value, httpx.Response) else httpx.Response(200, json=value)
    respx.get("https://api.github.com/orgs/acme/repos").mock(side_effect=handler)


def test_github_rate_limit_mid_pagination_is_partial_not_success(db, user, monkeypatch):
    monkeypatch.setattr(github_connector, "PER_PAGE", 2)
    store = make_store(db, user, connector_type=ConnectorType.GITHUB, url="https://github.com/acme")

    with respx.mock:
        _serve_github({1: [_repo(1), _repo(2)], 2: [_repo(3)]})
        assert refresh(db, store, user).result == RefreshResult.SUCCESS

    with respx.mock:
        _serve_github({1: [_repo(1), _repo(2)],
                       2: httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, json={"message": "API rate limit exceeded"})})
        run = refresh(db, store, user)

    run, _ = assert_healthy(db, store, run, result=RefreshResult.PARTIAL, status=StoreStatus.DEGRADED)
    assert catalogue(db, store.id)["3"][2] is True, "repo 3 was never fetched; it must not be deactivated"
    assert run.diagnostics["errors"][0]["kind"] == "rate_limited"


# ---------------------------------------------------------------- 5. partial JSON-LD crawl

def _ld_page(sku, name):
    return (f'<html><head><script type="application/ld+json">{{"@type":"Product","sku":"{sku}","name":"{name}",'
            f'"offers":{{"price":"5","availability":"https://schema.org/InStock"}}}}</script></head></html>')


def _serve_jsonld(c_response):
    home = '<html><head><title>S</title></head><body><a href="/products/a">a</a><a href="/products/b">b</a><a href="/products/c">c</a></body></html>'
    respx.route(method="GET", host="shop.example", path="/").mock(return_value=httpx.Response(200, text=home))
    respx.get("https://shop.example/products/a").mock(return_value=httpx.Response(200, text=_ld_page("A", "Alpha")))
    respx.get("https://shop.example/products/b").mock(return_value=httpx.Response(200, text=_ld_page("B", "Beta")))
    respx.get("https://shop.example/products/c").mock(return_value=c_response)


def test_partial_jsonld_crawl_preserves_unfetched_products(db, user):
    store = make_store(db, user, connector_type=ConnectorType.JSONLD)
    with respx.mock:
        _serve_jsonld(httpx.Response(200, text=_ld_page("C", "Gamma")))
        assert refresh(db, store, user).result == RefreshResult.SUCCESS

    with respx.mock:
        _serve_jsonld(httpx.Response(503))
        run = refresh(db, store, user)

    run, _ = assert_healthy(db, store, run, result=RefreshResult.PARTIAL, status=StoreStatus.DEGRADED)
    assert catalogue(db, store.id)["C"][2] is True
    assert run.diagnostics["errors"][0]["kind"] == "page_failed"


def test_jsonld_page_that_is_gone_404_is_applied_as_a_delisting(db, user):
    store = make_store(db, user, connector_type=ConnectorType.JSONLD)
    with respx.mock:
        _serve_jsonld(httpx.Response(200, text=_ld_page("C", "Gamma")))
        refresh(db, store, user)
    with respx.mock:
        _serve_jsonld(httpx.Response(404))
        run = refresh(db, store, user)

    assert_healthy(db, store, run, result=RefreshResult.SUCCESS, status=StoreStatus.READY)
    assert catalogue(db, store.id)["C"][2] is False


# ---------------------------------------------------------------- 6. database exception mid-write

def _fail_on_nth_upsert(monkeypatch, n, *, db_error: bool):
    """Fail while writing the Nth *changed* product, on whichever write path
    is active (batch size is 1, so a bulk batch is one product)."""
    calls = {"count": 0}

    def wrap(original):
        def flaky(session, **kwargs):
            calls["count"] += 1
            if calls["count"] == n:
                if db_error:
                    session.execute(text("SELECT 1/0"))  # real DB error: aborts the catalogue transaction
                raise RuntimeError("injected non-database failure")
            return original(session, **kwargs)
        return flaky
    monkeypatch.setattr(store_service, "_upsert_product", wrap(store_service._upsert_product))
    monkeypatch.setattr(store_service, "_bulk_upsert_batch", wrap(store_service._bulk_upsert_batch))
    return calls


@pytest.mark.parametrize("db_error", [True, False], ids=["db-error", "python-error"])
def test_exception_after_several_products_rolls_back_the_whole_run(db, user, monkeypatch, db_error):
    store = make_store(db, user)
    before = seed(db, monkeypatch, store, user, 5)

    use_fetch(monkeypatch, complete(np_(i, f"v2-{i}", price=500.0) for i in range(5)))
    calls = _fail_on_nth_upsert(monkeypatch, 4, db_error=db_error)
    run = refresh(db, store, user)

    assert calls["count"] == 4  # products 1-3 were written inside the transaction before the failure
    run, s = assert_healthy(db, store, run, result=RefreshResult.FAILED, status=StoreStatus.DEGRADED)
    assert catalogue(db, store.id) == before, "no product of the failed run may be committed"
    assert ("division by zero" if db_error else "injected") in run.error_message
    assert s.product_count == 5


def test_failure_on_a_store_with_no_catalogue_is_failed_not_degraded(db, user, monkeypatch):
    store = make_store(db, user)
    use_fetch(monkeypatch, complete([np_(1), np_(2)]))
    _fail_on_nth_upsert(monkeypatch, 2, db_error=True)
    run = refresh(db, store, user)
    assert_healthy(db, store, run, result=RefreshResult.FAILED, status=StoreStatus.FAILED)
    assert catalogue(db, store.id) == {}


# ---------------------------------------------------------------- 7. over-long fields

def test_overlong_tag_and_variant_fields_are_clipped_not_fatal(db, user, monkeypatch):
    store = make_store(db, user)
    long_id = "sku-" + "x" * 400
    product = np_(long_id, "N" * 800, tags=["t" * 300, "short"], variants=[NormalizedVariant(
        label="L" * 400, size="S" * 120, color="C" * 90, price=1.0,
        availability=ParsedAvailability.IN_STOCK, source_variant_id="V" * 300,
    )])
    product.brand = "B" * 400
    product.currency = "EUROPEAN-DOLLARS"
    use_fetch(monkeypatch, complete([product]))

    run = refresh(db, store, user)
    assert_healthy(db, store, run, result=RefreshResult.SUCCESS, status=StoreStatus.READY)

    p = db.query(Product).filter(Product.store_id == store.id).one()
    assert len(p.source_id) == 255 and len(p.name) == 500 and len(p.brand) == 255 and len(p.currency) == 8
    v = p.variants[0]
    assert (len(v.label), len(v.size), len(v.color), len(v.source_variant_id)) == (255, 50, 50, 255)
    assert sorted(len(t.name) for t in p.tags) == [5, 100]

    # The bounded identity is stable: a second refresh updates, never duplicates.
    run2 = refresh(db, store, user)
    assert run2.result == RefreshResult.SUCCESS
    assert db.query(Product).filter(Product.store_id == store.id).count() == 1


# ---------------------------------------------------------------- 8. concurrent refreshes

def _blocking_fetch(entered: threading.Event, release: threading.Event, result: FetchResult):
    def fetch():
        entered.set()
        assert release.wait(timeout=30), "test did not release the blocked fetch"
        return result
    return fetch


def test_concurrent_refresh_of_same_store_is_skipped_not_interleaved(db, user, monkeypatch):
    store = make_store(db, user)
    entered, release = threading.Event(), threading.Event()
    use_fetch(monkeypatch, _blocking_fetch(entered, release, complete([np_(1), np_(2)])))

    outcome = {}
    store_id, user_id = store.id, user.id  # plain values: ORM objects of `db` must not be touched from threads

    def first_refresh():
        session = SessionLocal()
        try:
            outcome["first"] = store_service.refresh_store(session, store_id=store_id, user_id=user_id).id
        finally:
            session.close()

    t = threading.Thread(target=first_refresh)
    t.start()
    assert entered.wait(timeout=10)

    second = refresh(db, store, user)  # runs while the first is mid-fetch
    assert second.result == RefreshResult.SKIPPED
    assert "already in progress" in second.error_message

    release.set()
    t.join(timeout=30)
    assert not t.is_alive()

    first = db.get(StoreRefresh, outcome["first"])
    assert_healthy(db, store, first, result=RefreshResult.SUCCESS, status=StoreStatus.READY)
    assert db.query(Product).filter(Product.store_id == store.id).count() == 2


def test_presumed_dead_refresh_is_taken_over_and_fenced_out(db, user, monkeypatch):
    """Run A stalls past the claim timeout; run B takes over and commits. When
    A finally wakes up it must not write its (older) data."""
    store = make_store(db, user)
    entered, release = threading.Event(), threading.Event()
    use_fetch(monkeypatch, _blocking_fetch(entered, release, complete([np_("stale-A")])))

    outcome = {}
    store_id, user_id = store.id, user.id  # plain values: ORM objects of `db` must not be touched from threads

    def stalled_refresh():
        session = SessionLocal()
        try:
            outcome["a"] = store_service.refresh_store(session, store_id=store_id, user_id=user_id).id
        finally:
            session.close()

    t = threading.Thread(target=stalled_refresh)
    t.start()
    assert entered.wait(timeout=10)

    # Age A's claim past the timeout, as if its process had hung.
    db.execute(update(Store).where(Store.id == store.id).values(
        last_refresh_started_at=datetime.utcnow() - timedelta(minutes=store_service.settings.refresh_claim_timeout_minutes + 5)))
    db.commit()

    use_fetch(monkeypatch, complete([np_("fresh-B")]))
    run_b = refresh(db, store, user)
    assert run_b.result == RefreshResult.SUCCESS

    release.set()
    t.join(timeout=30)
    run_a = db.get(StoreRefresh, outcome["a"])
    db.refresh(run_a)
    assert run_a.result == RefreshResult.FAILED and run_a.finished_at is not None

    assert_healthy(db, store, run_b, result=RefreshResult.SUCCESS, status=StoreStatus.READY)
    assert set(catalogue(db, store.id)) == {"fresh-B"}, "the superseded run must not have written anything"


def test_concurrent_refreshes_of_different_stores_sharing_a_new_tag(db, user, monkeypatch):
    """Tags are global; two stores creating the same new tag at once used to
    fail one refresh with a unique violation."""
    stores = [make_store(db, user, url=f"https://shop{i}.example") for i in range(2)]
    barrier = threading.Barrier(2)

    def fetch():
        barrier.wait(timeout=10)
        return complete([np_(1, tags=["brand-new-tag", "another-new-tag"])])
    use_fetch(monkeypatch, fetch)

    results = {}
    store_ids, user_id = [s.id for s in stores], user.id  # plain values for the worker threads

    def run(store_id):
        session = SessionLocal()
        try:
            results[store_id] = store_service.refresh_store(session, store_id=store_id, user_id=user_id).result
        finally:
            session.close()

    threads = [threading.Thread(target=run, args=(sid,)) for sid in store_ids]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=30)

    assert list(results.values()) == [RefreshResult.SUCCESS, RefreshResult.SUCCESS]
    assert db.query(Tag).filter(Tag.name.in_(["brand-new-tag", "another-new-tag"])).count() == 2


# ---------------------------------------------------------------- 9. retry after failure

def test_retry_after_failed_refresh_succeeds_and_history_is_accurate(db, user, monkeypatch):
    store = make_store(db, user)
    seed(db, monkeypatch, store, user, 3)

    use_fetch(monkeypatch, complete(np_(i, f"v2-{i}") for i in range(3)))
    _fail_on_nth_upsert(monkeypatch, 2, db_error=True)
    failed = refresh(db, store, user)
    assert failed.result == RefreshResult.FAILED

    monkeypatch.undo()  # remove the fault; keep the same fetch
    use_fetch(monkeypatch, complete(np_(i, f"v2-{i}") for i in range(3)))
    retried = refresh(db, store, user)

    assert_healthy(db, store, retried, result=RefreshResult.SUCCESS, status=StoreStatus.READY)
    assert {name for (name, _, _) in catalogue(db, store.id).values()} == {"v2-0", "v2-1", "v2-2"}
    history = [r.result for r in db.query(StoreRefresh).filter(StoreRefresh.store_id == store.id).order_by(StoreRefresh.started_at)]
    assert history == [RefreshResult.SUCCESS, RefreshResult.FAILED, RefreshResult.SUCCESS]


def test_store_stuck_by_the_old_code_can_be_refreshed(db, user, monkeypatch):
    """Pre-fencing code could leave a store in INDEXING forever with no claim."""
    store = make_store(db, user, status=StoreStatus.INDEXING)
    use_fetch(monkeypatch, complete([np_(1)]))
    run = refresh(db, store, user)
    assert_healthy(db, store, run, result=RefreshResult.SUCCESS, status=StoreStatus.READY)


# ---------------------------------------------------------------- 10. shrink guard

def test_suspicious_mass_reduction_trips_shrink_guard(db, user, monkeypatch):
    store = make_store(db, user)
    before = seed(db, monkeypatch, store, user, 20)

    use_fetch(monkeypatch, complete(np_(i, f"v2-{i}") for i in range(5)))  # would drop 15/20 = 75%
    run = refresh(db, store, user)

    run, s = assert_healthy(db, store, run, result=RefreshResult.PARTIAL, status=StoreStatus.DEGRADED)
    cat = catalogue(db, store.id)
    assert all(active for (_, _, active) in cat.values()), "guard must prevent deactivation"
    assert {cat[str(i)][0] for i in range(5)} == {f"v2-{i}" for i in range(5)}  # fetched products still updated
    assert {sid: v for sid, v in cat.items() if int(sid) >= 5} == {sid: v for sid, v in before.items() if int(sid) >= 5}
    assert "Shrink guard" in s.status_detail and run.products_deactivated == 0
    assert run.diagnostics["not_seen_active"] == 15


def test_reduction_within_guard_threshold_is_applied(db, user, monkeypatch):
    store = make_store(db, user)
    seed(db, monkeypatch, store, user, 20)
    use_fetch(monkeypatch, complete(np_(i) for i in range(15)))  # 5/20 = 25%
    run = refresh(db, store, user)
    run, _ = assert_healthy(db, store, run, result=RefreshResult.SUCCESS, status=StoreStatus.READY)
    assert run.products_deactivated == 5


def test_small_catalogues_are_exempt_from_shrink_guard(db, user, monkeypatch):
    store = make_store(db, user)
    seed(db, monkeypatch, store, user, 4)  # below refresh_shrink_guard_min_products
    use_fetch(monkeypatch, complete([np_(0)]))
    run = refresh(db, store, user)
    run, _ = assert_healthy(db, store, run, result=RefreshResult.SUCCESS, status=StoreStatus.READY)
    assert run.products_deactivated == 3


def test_shrink_guard_threshold_is_configurable(db, user, monkeypatch):
    store = make_store(db, user)
    seed(db, monkeypatch, store, user, 20)
    monkeypatch.setattr(store_service.settings, "refresh_shrink_guard_ratio", 0.8)
    use_fetch(monkeypatch, complete(np_(i) for i in range(5)))  # 75% <= 80%
    run = refresh(db, store, user)
    assert_healthy(db, store, run, result=RefreshResult.SUCCESS, status=StoreStatus.READY)


def test_incomplete_fetch_is_partial_even_with_every_product_present(db, user, monkeypatch):
    """An incomplete flag alone is enough to withhold deactivation and SUCCESS."""
    store = make_store(db, user)
    seed(db, monkeypatch, store, user, 3)
    use_fetch(monkeypatch, FetchResult(
        products=[np_(0), np_(1), np_(2)], complete=False,
        errors=[FetchIssue(FetchIssueKind.LIMIT_REACHED, "hit max_products_per_store")],
    ))
    run = refresh(db, store, user)
    assert_healthy(db, store, run, result=RefreshResult.PARTIAL, status=StoreStatus.DEGRADED)


def test_back_in_stock_alert_is_only_queued_by_a_committed_refresh(db, user, monkeypatch):
    """Transactional outbox: the alert is marked triggered and its email job
    enqueued inside the catalogue transaction, so a rolled-back refresh
    leaves neither behind; a committed one leaves exactly one email job,
    which the worker delivers."""
    from app.jobs.worker import Worker
    from app.models.engagement import Alert
    from app.models.job import Job

    store = make_store(db, user)
    use_fetch(monkeypatch, complete([np_(1, availability=ParsedAvailability.OUT_OF_STOCK), np_(2)]))
    refresh(db, store, user)
    product = db.query(Product).filter(Product.store_id == store.id, Product.source_id == "1").one()
    db.add(Alert(user_id=user.id, product_id=product.id, email="me@example.com"))
    db.commit()

    restock = complete([np_(1), np_(2, price=99.0)])  # product 1 back in stock, product 2 also changed
    use_fetch(monkeypatch, restock)
    _fail_on_nth_upsert(monkeypatch, 2, db_error=True)  # ...but the run fails after writing product 1
    refresh(db, store, user)

    db.expire_all()
    assert db.query(Alert).one().triggered_at is None
    assert db.query(Job).filter(Job.job_type == "alert_email").count() == 0

    monkeypatch.undo()
    use_fetch(monkeypatch, restock)
    assert refresh(db, store, user).result == RefreshResult.SUCCESS
    db.expire_all()
    assert db.query(Alert).one().triggered_at is not None
    email_jobs = db.query(Job).filter(Job.job_type == "alert_email").all()
    assert len(email_jobs) == 1 and email_jobs[0].payload["email"] == "me@example.com"

    # Each *committed* refresh also queues one product-knowledge sync (same
    # outbox); the failed run queued none.
    knowledge_jobs = db.query(Job).filter(Job.job_type == "knowledge_sync_store").count()
    assert knowledge_jobs == 2

    sent = []
    monkeypatch.setattr("app.alerts.email_service.send_back_in_stock_email", lambda **kw: sent.append(kw))
    assert Worker(poll_interval=0).drain() == 1 + knowledge_jobs
    assert [s["to"] for s in sent] == ["me@example.com"]


def test_unchanged_products_are_skipped_but_still_marked_seen(db, user, monkeypatch, write_path):
    store = make_store(db, user)
    fetch = complete([np_(i, variants=[NormalizedVariant(label="M", size="M", price=1.0)]) for i in range(5)])
    use_fetch(monkeypatch, fetch)
    first = refresh(db, store, user)
    before = {p.source_id: p.last_updated for p in db.query(Product).filter(Product.store_id == store.id)}

    use_fetch(monkeypatch, complete(list(fetch.products[:4])))  # same content; product 4 delisted
    second = refresh(db, store, user)
    second, _ = assert_healthy(db, store, second, result=RefreshResult.SUCCESS, status=StoreStatus.READY)

    if write_path == "bulk":
        assert second.diagnostics["products_unchanged"] == 4 and second.diagnostics["products_changed"] == 0
        after = {p.source_id: p.last_updated for p in db.query(Product).filter(Product.store_id == store.id)}
        assert all(after[sid] == before[sid] for sid in map(str, range(4))), "unchanged rows were rewritten"
    seen = {p.source_id for p in db.query(Product).filter(Product.last_seen_run_id == second.id)}
    assert seen == {"0", "1", "2", "3"}
    assert catalogue(db, store.id)["4"][2] is False and second.products_deactivated == 1
    assert first.id != second.id
