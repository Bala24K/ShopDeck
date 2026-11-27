"""
Product knowledge end to end: deck catalogues and discovery listings become
RAG documents, stay in sync with their source rows, and power grounded
answers about the products a person is looking at. Isolated test DB.
"""
import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.database.session import SessionLocal
from app.discovery.connectors import registry as connector_registry
from app.jobs.worker import Worker
from app.knowledge.sync import sync_listing_documents, sync_store_documents
from app.models.discovery import Listing, Review, ReviewEvidence
from app.models.document import Document, DocumentChunk
from app.models.job import Job
from app.models.product import Product
from app.models.store import ConnectorType, Store, StoreStatus
from app.models.user import User
from app.parsers.base import FetchResult, NormalizedProduct, NormalizedVariant, ParsedAvailability
from app.services import store_service
from app.services.current_user import get_or_create_default_user
from tests.discovery_fakes import BEHAVIOURS, Behaviour, FixtureConnector, tee

pytestmark = pytest.mark.db


# ------------------------------------------------------------------ helpers

@pytest.fixture
def owner():
    with SessionLocal() as s:
        user = get_or_create_default_user(s)   # the API's user while auth is not required
        s.expunge(user)
        return user


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)


def make_store(user, name="Nobero"):
    with SessionLocal() as s:
        store = Store(user_id=user.id, name=name, url=f"https://{name.lower()}.example", domain=f"{name.lower()}.example",
                      connector_type=ConnectorType.SHOPIFY_JSON, status=StoreStatus.READY)
        s.add(store)
        s.commit()
        return store.id


def refresh(store_id, user_id, products, monkeypatch):
    class Fake:
        def fetch_products(self, *, limit):
            return FetchResult(products=products, complete=True)
    monkeypatch.setattr(store_service, "build_connector", lambda *a, **k: Fake())
    with SessionLocal() as s:
        run = store_service.refresh_store(s, store_id=store_id, user_id=user_id)
        assert run.result.value == "success", run.error_message


def tee_product(sid, name, price, description, material=None, availability=ParsedAvailability.IN_STOCK):
    return NormalizedProduct(
        source_id=sid, name=name, price=price, currency="INR", product_url=f"https://nobero.example/products/{sid}",
        availability=availability, description=description, brand="Nobero", tags=["tees"],
        raw_attributes={"material": material} if material else None,
        variants=[NormalizedVariant(label=f"{size} / Black", size=size, price=price, availability=ParsedAvailability.IN_STOCK)
                  for size in ("M", "L")],
    )


CATALOGUE = [
    tee_product("t1", "Oversized Heavyweight Tee", 799.0, "<p>Thick 240 GSM fabric with a boxy fit.</p>", material="100% cotton"),
    tee_product("t2", "Linen Summer Shirt", 1499.0, "<p>Airy linen weave for hot days.</p>", material="linen"),
    tee_product("t3", "Graphic Print Tee", 599.0, "<p>Soft jersey with a front print.</p>", material="cotton blend"),
]


def docs(**where):
    with SessionLocal() as s:
        q = select(Document)
        for k, v in where.items():
            q = q.where(getattr(Document, k) == v)
        return s.execute(q).scalars().all()


def jobs(job_type):
    with SessionLocal() as s:
        return s.execute(select(Job).where(Job.job_type == job_type)).scalars().all()


def chunk_ids(document_id):
    with SessionLocal() as s:
        return sorted(str(i) for i in s.execute(select(DocumentChunk.id).where(DocumentChunk.document_id == document_id)).scalars())


# ------------------------------------------------------------------ deck catalogue -> documents

def test_store_refresh_queues_document_generation_and_the_worker_builds_them(owner, monkeypatch):
    sid = make_store(owner)
    refresh(sid, owner.id, CATALOGUE, monkeypatch)

    queued = jobs("knowledge_sync_store")
    assert len(queued) == 1 and queued[0].payload == {"store_id": str(sid)}   # outbox: committed with the catalogue
    assert docs(source_kind="catalogue_product") == []                         # nothing until the worker runs

    Worker(poll_interval=0).drain()
    generated = docs(source_kind="catalogue_product")
    assert len(generated) == 3
    for d in generated:
        assert d.user_id == owner.id and d.allowed_roles == []                 # private to the deck owner
        assert d.status == "ready" and d.content_hash and d.product_id
        assert d.source_uri.startswith("https://nobero.example/products/")
    heavy = next(d for d in generated if d.title == "Oversized Heavyweight Tee")
    assert "Price: ₹799." in heavy.content and "Material: 100% cotton." in heavy.content
    assert "Thick 240 GSM fabric" in heavy.content and "<p>" not in heavy.content
    with SessionLocal() as s:
        chunks = s.execute(select(DocumentChunk).where(DocumentChunk.document_id == heavy.id)).scalars().all()
    assert {c.metadata_json["section"] for c in chunks} == {"overview", "attributes", "variants", "description"}
    assert all(c.embedding is not None and c.embedding_model for c in chunks)
    assert all(c.content.startswith("Oversized Heavyweight Tee · Nobero · ") for c in chunks)
    assert queued and jobs("knowledge_sync_store")[0].status == "completed"


def test_resync_skips_unchanged_products_and_rebuilds_changed_ones(owner, monkeypatch):
    sid = make_store(owner)
    refresh(sid, owner.id, CATALOGUE, monkeypatch)
    with SessionLocal() as s:
        first = sync_store_documents(s, sid)
    assert first.created == 3
    t2 = next(d for d in docs(source_kind="catalogue_product") if d.title == "Linen Summer Shirt")
    before = chunk_ids(t2.id)

    with SessionLocal() as s:
        again = sync_store_documents(s, sid)
    assert (again.created, again.updated, again.unchanged, again.chunks) == (0, 0, 3, 0)
    assert chunk_ids(t2.id) == before                                           # not re-chunked or re-embedded

    changed = [CATALOGUE[0], tee_product("t2", "Linen Summer Shirt", 1299.0, "<p>Airy linen weave for hot days.</p>", material="linen"),
               CATALOGUE[2]]
    refresh(sid, owner.id, changed, monkeypatch)
    with SessionLocal() as s:
        third = sync_store_documents(s, sid)
    assert (third.updated, third.unchanged) == (1, 2)
    t2_after = next(d for d in docs(source_kind="catalogue_product") if d.title == "Linen Summer Shirt")
    assert t2_after.id == t2.id and "Price: ₹1,299." in t2_after.content
    assert chunk_ids(t2.id) != before


def test_delisted_products_lose_their_documents_and_removing_the_store_removes_all(owner, monkeypatch):
    sid = make_store(owner)
    refresh(sid, owner.id, CATALOGUE, monkeypatch)
    with SessionLocal() as s:
        sync_store_documents(s, sid)
    refresh(sid, owner.id, CATALOGUE[:2], monkeypatch)       # complete fetch without t3 -> t3 deactivated
    with SessionLocal() as s:
        stats = sync_store_documents(s, sid)
    assert stats.deleted == 1
    assert sorted(d.title for d in docs(source_kind="catalogue_product")) == ["Linen Summer Shirt", "Oversized Heavyweight Tee"]

    with SessionLocal() as s:
        store_service.remove_store(s, user_id=owner.id, store_id=sid)
    assert docs(source_kind="catalogue_product") == []
    with SessionLocal() as s:
        assert s.execute(select(func.count()).select_from(DocumentChunk)).scalar_one() == 0


def test_ask_about_deck_products_is_grounded_in_product_documents(owner, client, monkeypatch):
    sid = make_store(owner)
    refresh(sid, owner.id, CATALOGUE, monkeypatch)            # no worker run: /products/ask syncs what it needs
    with SessionLocal() as s:
        ids = [str(i) for i in s.execute(select(Product.id).where(Product.store_id == sid)).scalars()]

    resp = client.post("/products/ask", json={"question": "Which shirt is made of linen and what is its price?", "product_ids": ids})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["grounded"] is True and body["evidence"]
    assert {e["source_kind"] for e in body["evidence"]} == {"catalogue_product"}
    assert body["evidence"][0]["document_title"] == "Linen Summer Shirt"
    assert "Linen Summer Shirt" in body["answer"] and "₹1,499" in body["answer"]
    cited = body["citations"][0]
    assert cited["source_uri"] == "https://nobero.example/products/t2" and cited["product_id"]

    # restricted to a subset: only those products can be evidence
    one = client.post("/products/ask", json={"question": "What is the price?", "product_ids": ids[:1]}).json()
    assert {e["product_id"] for e in one["evidence"]} == {ids[0]}


def test_deck_documents_are_private_to_their_owner(owner, monkeypatch):
    from app.rag.engine import RAGEngine
    from app.rag.schemas import RAGQueryRequest

    sid = make_store(owner)
    refresh(sid, owner.id, CATALOGUE, monkeypatch)
    with SessionLocal() as s:
        sync_store_documents(s, sid)
        stranger = User(email=f"other-{uuid.uuid4()}@shopdeck.local", role="user")
        s.add(stranger)
        s.commit()
        mine = RAGEngine().ask(s, request=RAGQueryRequest(question="linen shirt price", scope="deck"), user=s.get(User, owner.id))
        theirs = RAGEngine().ask(s, request=RAGQueryRequest(question="linen shirt price", scope="all"), user=stranger)
    assert mine.evidence
    assert theirs.evidence == [] and theirs.grounded is False


def test_uploaded_documents_are_unaffected_and_generated_ones_cannot_be_deleted_by_hand(owner, client, monkeypatch):
    sid = make_store(owner)
    refresh(sid, owner.id, CATALOGUE, monkeypatch)
    with SessionLocal() as s:
        sync_store_documents(s, sid)
    up = client.post("/documents/ingest-text", json={"title": "Care guide", "content": "Wash linen in cold water.",
                                                    "filename": "care.txt", "sync": True})
    assert up.status_code in (200, 201, 202), up.text

    only_docs = client.post("/ask", json={"question": "How do I wash linen?", "scope": "documents"}).json()
    assert only_docs["evidence"] and {e["source_kind"] for e in only_docs["evidence"]} == {"upload"}
    assert all(c["source_uri"] is None for c in only_docs["citations"])

    listed = client.get("/documents", params={"source_kind": "catalogue_product"}).json()
    assert len(listed) == 3 and all(d["product_id"] for d in listed)
    assert client.delete(f"/documents/{listed[0]['id']}").status_code == 409


# ------------------------------------------------------------------ research listings -> documents

@pytest.fixture
def fixture_retailer():
    connector_registry.register(FixtureConnector)
    BEHAVIOURS.clear()
    yield
    connector_registry.unregister("test_fixture")
    BEHAVIOURS.clear()


def add_retailer(key, behaviour):
    from app.models.discovery import Retailer

    BEHAVIOURS[key] = behaviour
    with SessionLocal() as s:
        s.add(Retailer(key=key, name="Fixture Apparel", connector_type="test_fixture", base_url=f"https://{key}.invalid",
                       region="IN", currency="INR", categories=[], status="live"))
        s.commit()


TEES = [
    tee("a1", "Organic Cotton Crew Tee", 699, description="Breathable organic cotton, 180 GSM, regular fit."),
    tee("a2", "Polyester Training Tee", 549, description="Quick-dry polyester for workouts."),
]


def wait_done(client, sid, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        body = client.get(f"/discover/search/{sid}").json()
        if body["session"]["status"] in ("done", "failed"):
            return body
        time.sleep(0.1)
    raise AssertionError("search did not finish")


def test_research_results_become_documents_and_answers_cite_the_listing(fixture_retailer, client):
    add_retailer("fx", Behaviour(pages=[TEES]))
    sid = client.post("/discover/search", json={"query": "cotton t-shirt under 800 rupees"}).json()["session_id"]
    results = wait_done(client, sid)
    assert results["results"]
    assert jobs("knowledge_sync_listings")                     # queued alongside matching

    # asked before the worker ran: the endpoint syncs the session's listings first
    resp = client.post(f"/discover/search/{sid}/ask", json={"question": "Which tee is organic cotton and how heavy is the fabric?"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert {e["source_kind"] for e in body["evidence"]} == {"discovery_listing"}
    assert body["evidence"][0]["document_title"] == "Organic Cotton Crew Tee"
    assert "180 GSM" in body["answer"]
    assert body["citations"][0]["source_uri"] == "https://fixture.invalid/p/a1"
    shared = docs(source_kind="discovery_listing")
    assert len(shared) == 2 and all(d.user_id is None and d.allowed_roles == ["*"] for d in shared)

    # the queued job is now a no-op (content unchanged)
    Worker(poll_interval=0).drain()
    done = [j for j in jobs("knowledge_sync_listings") if j.status == "completed"]
    assert done and all((j.result_json or {}).get("created", 0) == 0 for j in done)


def test_reviews_and_review_themes_are_part_of_the_listing_document(fixture_retailer, client):
    add_retailer("fx", Behaviour(pages=[TEES]))
    sid = client.post("/discover/search", json={"query": "cotton t-shirt"}).json()["session_id"]
    wait_done(client, sid)
    with SessionLocal() as s:
        lid = s.execute(select(Listing.id).where(Listing.source_product_id == "a1")).scalar_one()
        review = Review(listing_id=lid, source_review_id="r1", rating=4.0, title="Shrank a bit",
                        body="Comfortable but it shrank after the first wash.", text_hash="h1", flags=[], verified_purchase=True)
        s.add(review)
        s.flush()
        s.add(ReviewEvidence(review_id=review.id, listing_id=lid, theme_key="shrinkage", polarity="negative",
                             quote="it shrank after the first wash", quote_start=19, quote_end=49, method="lexicon", confidence=0.8))
        s.commit()
        sync_listing_documents(s, [lid])
    doc = docs(listing_id=lid)[0]
    assert "Review (4/5, verified purchase): Shrank a bit. Comfortable but it shrank after the first wash." in doc.content
    assert 'Shrinkage (negative, 1 mention): "it shrank after the first wash".' in doc.content

    body = client.post(f"/discover/search/{sid}/ask", json={"question": "Does it shrink after washing?"}).json()
    sections = {e["section"] for e in body["evidence"] if e["listing_id"] == str(lid)}
    assert sections & {"reviews", "review_themes"}
    assert "shrank" in body["answer"]


def test_ask_refuses_listings_outside_the_session_and_sessions_without_results(fixture_retailer, client):
    add_retailer("fx", Behaviour(pages=[TEES]))
    sid = client.post("/discover/search", json={"query": "cotton t-shirt"}).json()["session_id"]
    wait_done(client, sid)
    outsider = str(uuid.uuid4())
    resp = client.post(f"/discover/search/{sid}/ask", json={"question": "price?", "listing_ids": [outsider]})
    assert resp.status_code == 409
    assert client.post(f"/discover/search/{uuid.uuid4()}/ask", json={"question": "price?"}).status_code == 404


def test_concurrent_syncs_of_the_same_listings_write_one_document_each(fixture_retailer, client):
    add_retailer("fx", Behaviour(pages=[TEES]))
    wait_done(client, client.post("/discover/search", json={"query": "cotton t-shirt"}).json()["session_id"])
    with SessionLocal() as s:
        ids = s.execute(select(Listing.id)).scalars().all()
    errors = []

    def go():
        try:
            with SessionLocal() as s:
                sync_listing_documents(s, ids)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(docs(source_kind="discovery_listing")) == len(ids)
    with SessionLocal() as s:
        per_doc = s.execute(select(DocumentChunk.document_id, func.count(), func.count(func.distinct(DocumentChunk.chunk_index)))
                            .group_by(DocumentChunk.document_id)).all()
    assert all(n == distinct for _, n, distinct in per_doc)    # no doubled chunks from interleaved writers


def test_embedding_outage_keeps_lexical_retrieval_and_retries_later(fixture_retailer, client):
    add_retailer("fx", Behaviour(pages=[TEES]))
    wait_done(client, client.post("/discover/search", json={"query": "cotton t-shirt"}).json()["session_id"])
    with SessionLocal() as s:
        ids = s.execute(select(Listing.id)).scalars().all()

    class Down:
        model_id = "hash-v1"

        def embed_documents(self, texts):
            raise RuntimeError("embedding service unavailable")

    with SessionLocal() as s:
        stats = sync_listing_documents(s, ids, embedder=Down())
    assert stats.embedding_failed == len(ids)
    stored = docs(source_kind="discovery_listing")
    assert stored and all(d.content_hash is None for d in stored)              # marked for retry
    with SessionLocal() as s:
        assert s.execute(select(func.count()).select_from(DocumentChunk).where(DocumentChunk.embedding.is_(None))).scalar_one() > 0
        retry = sync_listing_documents(s, ids)
    assert retry.updated == len(ids) and retry.embedding_failed == 0
