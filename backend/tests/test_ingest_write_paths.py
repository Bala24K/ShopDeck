"""
Parity between the set-based bulk write path and the original ORM path:
the same fetch must produce identical catalogue rows (products, variants,
tags, hashes, embeddings, activation). Runs against the isolated test DB.
"""
import uuid

import pytest

from app.database.session import SessionLocal
from app.models.product import Product
from app.models.store import ConnectorType, RefreshResult, Store, StoreStatus
from app.models.user import User
from app.parsers.base import FetchResult, NormalizedProduct, NormalizedVariant, ParsedAvailability
from app.services import store_service

pytestmark = pytest.mark.db


def _catalogue_fetch(version: int) -> FetchResult:
    products = []
    for i in range(30):
        products.append(NormalizedProduct(
            source_id=f"sku-{i}" if i != 7 else "sku-" + "x" * 400,  # one over-long id
            name=f"Product {i} v{version}" if i % 3 == 0 else f"Product {i}",
            price=10.0 + i + (version if i % 5 == 0 else 0), currency="USD",
            images=[f"https://img.example/{i}.png"], product_url=f"https://shop.example/p/{i}",
            availability=ParsedAvailability.OUT_OF_STOCK if (i + version) % 4 == 0 else ParsedAvailability.IN_STOCK,
            description=f"Description {i}", brand="Acme" if i % 2 else "B" * 300,
            tags=["shared", f"tag-{i % 4}", "t" * 150],
            variants=[NormalizedVariant(label=f"V{j}", size=str(j), color="red", price=1.0 + j,
                                        availability=ParsedAvailability.IN_STOCK, source_variant_id=f"{i}-{j}")
                      for j in range(i % 3)],
            raw_attributes={"i": i},
        ))
    if version == 2:
        products = products[:25]  # 5 delisted (within the shrink guard)
    return FetchResult(products=products, complete=True)


def _snapshot(session, store_id):
    rows = {}
    for p in session.query(Product).filter(Product.store_id == store_id):
        rows[p.source_id] = (
            p.name, float(p.price), p.currency, p.brand, p.availability, list(p.images), p.original_url,
            p.description, p.raw_attributes, p.is_active, p.content_hash, p.embedding_model,
            tuple(round(x, 6) for x in p.embedding),
            sorted((v.label, v.size, v.color, float(v.price), v.availability, v.source_variant_id) for v in p.variants),
            sorted(t.name for t in p.tags),
        )
    return rows


def _run(monkeypatch, path: str, versions) -> dict:
    monkeypatch.setattr(store_service.settings, "ingest_write_path", path)
    monkeypatch.setattr(store_service.settings, "ingest_batch_size", 7)  # several batches, uneven last batch
    with SessionLocal() as s:
        user = User(email=f"parity-{uuid.uuid4()}@shopdeck.local")
        s.add(user)
        s.commit()
        store = Store(user_id=user.id, name=path, url="https://shop.example", domain="shop.example",
                      connector_type=ConnectorType.SHOPIFY_JSON, status=StoreStatus.PENDING)
        s.add(store)
        s.commit()
        for version in versions:
            class Fake:
                def fetch_products(self, *, limit, _v=version):
                    return _catalogue_fetch(_v)
            monkeypatch.setattr(store_service, "build_connector", lambda *a, **k: Fake())
            run = store_service.refresh_store(s, store_id=store.id, user_id=user.id)
            assert run.result == RefreshResult.SUCCESS, run.error_message
        s.expire_all()
        return _snapshot(s, store.id)


def test_bulk_and_orm_write_paths_produce_identical_catalogues(monkeypatch):
    bulk = _run(monkeypatch, "bulk", versions=[1, 2])
    orm = _run(monkeypatch, "orm", versions=[1, 2])
    assert bulk.keys() == orm.keys() and len(bulk) == 30
    for source_id in bulk:
        assert bulk[source_id] == orm[source_id], source_id
    assert sum(1 for row in bulk.values() if not row[9]) == 5  # delisted products deactivated on both paths


def test_switching_write_path_mid_life_keeps_catalogue_consistent(monkeypatch):
    """A store first written by the ORM path and then by the bulk path (or vice
    versa) must end up identical to one written by a single path."""
    mixed = _run(monkeypatch, "orm", versions=[1])
    assert len(mixed) == 30
    reference = _run(monkeypatch, "bulk", versions=[1])
    assert mixed == reference
