"""
Product retrieval and catalogue queries: hybrid RRF search with SQL-side
filters, authorization scoping, N+1 elimination, keyset pagination, and
embedding-model/dimension handling. Runs against the isolated test DB.
"""
import uuid

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.database.session import SessionLocal, engine
from app.models.product import Product
from app.models.store import ConnectorType, Store, StoreStatus
from app.models.user import User
from app.parsers.base import FetchResult, NormalizedProduct, NormalizedVariant, ParsedAvailability
from app.search import hybrid
from app.services import store_service
from app.services.current_user import get_or_create_default_user

pytestmark = pytest.mark.db


def _ingest(store_id, user_id, products, monkeypatch):
    class Fake:
        def fetch_products(self, *, limit):
            return FetchResult(products=products, complete=True)
    monkeypatch.setattr(store_service, "build_connector", lambda *a, **k: Fake())
    monkeypatch.setattr(store_service.settings, "max_products_per_store", 10_000)
    with SessionLocal() as s:
        run = store_service.refresh_store(s, store_id=store_id, user_id=user_id)
        assert run.result.value == "success", run.error_message


def _store(session, user, name="Shop"):
    store = Store(user_id=user.id, name=name, url=f"https://{name.lower()}.example", domain=f"{name.lower()}.example",
                  connector_type=ConnectorType.SHOPIFY_JSON, status=StoreStatus.READY)
    session.add(store)
    session.commit()
    session.refresh(store)
    session.expunge(store)  # usable after the session closes
    return store


def _p(sid, name, price=10.0, availability=ParsedAvailability.IN_STOCK, **kw):
    return NormalizedProduct(source_id=str(sid), name=name, price=price, currency="USD",
                             product_url=f"https://shop.example/p/{sid}", availability=availability, **kw)


@pytest.fixture
def owner():
    with SessionLocal() as s:
        user = get_or_create_default_user(s)  # the API's user while auth is not required
        s.expunge(user)
        return user


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


def test_price_filter_is_applied_in_sql_not_after_the_candidate_limit(owner, monkeypatch):
    """Old behaviour: top-N keyword candidates first, price filter in Python after,
    so matching products outside the candidate pool were silently missing."""
    with SessionLocal() as s:
        store = _store(s, owner)
    _ingest(store.id, owner.id, [_p(i, f"Cotton shirt {i}", price=float(i)) for i in range(1, 301)], monkeypatch)

    with SessionLocal() as s:
        results = hybrid.search_products(s, user_id=owner.id, query="shirt", min_price=290, limit=40)
    assert sorted(float(r.product.price) for r in results) == [float(i) for i in range(290, 301)]


def test_hybrid_ranks_lexical_matches_and_reports_component_scores(owner, monkeypatch):
    with SessionLocal() as s:
        store = _store(s, owner)
    _ingest(store.id, owner.id, [
        _p(1, "Wanderer Denim Jacket"), _p(2, "Denim jeans"), _p(3, "Linen trousers"),
    ], monkeypatch)
    with SessionLocal() as s:
        results = hybrid.search_products(s, user_id=owner.id, query="denim jacket", limit=10)
    assert results[0].product.name == "Wanderer Denim Jacket"
    assert results[0].rank_lexical == 1 and results[0].rank_semantic is not None
    assert 0 < results[0].score <= 1


def test_semantic_arm_finds_typos_the_lexical_arm_misses(owner, monkeypatch):
    with SessionLocal() as s:
        store = _store(s, owner)
    _ingest(store.id, owner.id, [_p(1, "Wanderer Denim Jacket"), _p(2, "Ceramic coffee mug")], monkeypatch)
    with SessionLocal() as s:
        results = hybrid.search_products(s, user_id=owner.id, query="wandrer denm jackt", limit=10)
    assert [r.product.name for r in results][:1] == ["Wanderer Denim Jacket"]
    assert results[0].rank_lexical is None and results[0].semantic_score >= store_service.settings.product_semantic_min_similarity


def test_nonsense_query_returns_nothing(owner, monkeypatch):
    with SessionLocal() as s:
        store = _store(s, owner)
    _ingest(store.id, owner.id, [_p(i, f"Cotton shirt {i}") for i in range(20)], monkeypatch)
    with SessionLocal() as s:
        assert hybrid.search_products(s, user_id=owner.id, query="qqqq zzzz xxxx", limit=10) == []


def test_search_is_scoped_to_the_owner_active_and_filters(owner, monkeypatch):
    with SessionLocal() as s:
        mine = _store(s, owner, "Mine")
        stranger = User(email=f"s-{uuid.uuid4()}@shopdeck.local")
        s.add(stranger)
        s.commit()
        theirs = _store(s, stranger, "Theirs")
        stranger_id = stranger.id
    _ingest(mine.id, owner.id, [_p(1, "Red lamp", availability=ParsedAvailability.OUT_OF_STOCK), _p(2, "Blue lamp")], monkeypatch)
    _ingest(theirs.id, stranger_id, [_p(9, "Green lamp")], monkeypatch)
    with SessionLocal() as s:
        s.query(Product).filter(Product.source_id == "2").update({"is_active": False})
        s.commit()
        names = {r.product.name for r in hybrid.search_products(s, user_id=owner.id, query="lamp", limit=10)}
        assert names == {"Red lamp"}  # never another user's products, never inactive ones
        assert hybrid.search_products(s, user_id=owner.id, query="lamp", availability="in_stock") == []


def test_search_endpoint_query_count_does_not_grow_with_results(owner, monkeypatch, client):
    with SessionLocal() as s:
        store = _store(s, owner)
    _ingest(store.id, owner.id, [
        _p(i, f"Wool scarf {i}", tags=[f"t{i}", "winter"], variants=[NormalizedVariant(label="S", size="S"), NormalizedVariant(label="M", size="M")])
        for i in range(60)
    ], monkeypatch)

    def count_statements(limit):
        statements = []
        listener = lambda conn, cursor, statement, *a: statements.append(statement)  # noqa: E731
        event.listen(engine, "before_cursor_execute", listener)
        try:
            resp = client.get("/search", params={"q": "scarf", "limit": limit})
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        assert resp.status_code == 200
        return len(resp.json()["results"]), len(statements)

    small_n, small_q = count_statements(5)
    big_n, big_q = count_statements(50)
    assert (small_n, big_n) == (5, 50)
    assert big_q == small_q, f"query count grew with result count ({small_q} -> {big_q}): N+1"


def _page_all(client, **params):
    seen, cursor = [], None
    for _ in range(100):
        query = {**params, **({"cursor": cursor} if cursor else {})}
        body = client.get("/products", params=query).json()
        seen.extend(body["items"])
        cursor = body["next_cursor"]
        if not cursor:
            return seen
    raise AssertionError("pagination did not terminate")


@pytest.mark.parametrize("sort, order", [("name", "asc"), ("name", "desc"), ("price", "asc"), ("price", "desc"), ("updated", "desc")])
def test_catalogue_keyset_pagination_visits_every_row_once_in_order(owner, monkeypatch, client, sort, order):
    with SessionLocal() as s:
        store = _store(s, owner)
    products = [_p(i, f"Item {i % 50:02d}", price=None if i % 7 == 0 else float(i % 13)) for i in range(250)]
    _ingest(store.id, owner.id, products, monkeypatch)

    rows = _page_all(client, sort=sort, order=order, limit=37)
    assert len(rows) == 250 and len({r["id"] for r in rows}) == 250

    key = {"name": "name", "price": "price", "updated": "last_updated"}[sort]
    values = [r[key] for r in rows]
    non_null = [v for v in values if v is not None]
    assert non_null == sorted(non_null, reverse=order == "desc")
    if sort == "price":  # NULLs last in both directions
        first_null = values.index(None)
        assert all(v is None for v in values[first_null:])


def test_catalogue_filters_total_and_validation(owner, monkeypatch, client):
    with SessionLocal() as s:
        store = _store(s, owner)
    _ingest(store.id, owner.id, [
        _p(1, "Desk lamp", price=30), _p(2, "Floor lamp", price=90), _p(3, "Mug", price=8, availability=ParsedAvailability.OUT_OF_STOCK),
    ], monkeypatch)
    body = client.get("/products", params={"q": "lamp", "max_price": 50, "include_total": "true"}).json()
    assert [r["name"] for r in body["items"]] == ["Desk lamp"] and body["total"] == 1
    assert [r["name"] for r in client.get("/products", params={"availability": "out_of_stock"}).json()["items"]] == ["Mug"]
    assert client.get("/products", params={"cursor": "not-a-cursor"}).status_code == 400


def test_embedding_dimension_mismatch_is_rejected_up_front(monkeypatch):
    from app.search.embeddings import factory

    monkeypatch.setattr(factory.settings, "embedding_provider", "openai")
    monkeypatch.setattr(factory.settings, "embedding_dimension", 1536)
    factory._build_provider.cache_clear()
    try:
        with pytest.raises(factory.EmbeddingConfigurationError, match="vector\\(256\\)"):
            factory.get_embedding_provider()
    finally:
        factory._build_provider.cache_clear()


@respx.mock
def test_openai_provider_requests_the_configured_dimension():
    from app.search.embeddings.openai_provider import OpenAIEmbeddingProvider

    route = respx.post("https://api.openai.com/v1/embeddings").mock(
        return_value=httpx.Response(200, json={"data": [{"embedding": [0.0] * 256}]}))
    provider = OpenAIEmbeddingProvider(api_key="test", dimension=256)
    assert len(provider.embed_query("hello")) == 256
    import json
    assert json.loads(route.calls[0].request.content)["dimensions"] == 256
    assert provider.model_id == "openai:text-embedding-3-small:256"


def test_document_vectors_from_another_model_are_not_compared():
    from sqlalchemy import update

    from app.models.document import DocumentChunk
    from app.search.document_search import search_documents_hybrid
    from app.services.document_service import ingest_document_synchronous

    with SessionLocal() as s:
        user = get_or_create_default_user(s)
        doc = ingest_document_synchronous(s, user_id=user.id, filename="vec.txt",
                                          content_bytes=b"Vector databases store embeddings for retrieval.", title="Vectors")
        assert all(c.embedding_model for c in doc.chunks)
        hits = search_documents_hybrid(s, query="vectr databse", user_id=user.id)
        assert any(h.rank_semantic for h in hits if h.document.id == doc.id)

        s.execute(update(DocumentChunk).where(DocumentChunk.document_id == doc.id).values(embedding_model="some-other-model:256"))
        s.commit()
        hits = search_documents_hybrid(s, query="vectr databse", user_id=user.id)
        assert not any(h.rank_semantic for h in hits if h.document.id == doc.id)
