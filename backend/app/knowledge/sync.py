"""
Keeps product knowledge documents in step with their source rows.

Idempotent and safe to run concurrently:
  * the document is upserted on its unique source key (product_id or
    listing_id; partial unique indexes from migration a3c5e7f9b1d2), and
    the upsert's row lock serialises two writers of the same document;
  * sources are processed in sorted id order, so overlapping batches can't
    deadlock;
  * an unchanged document (same content hash: content, builder version and
    embedding model) is skipped, with no re-chunking and no re-embedding;
  * if embedding fails, the chunks are still stored (lexical retrieval
    keeps working) but content_hash stays NULL, so the next sync retries.

Catalogue documents belong to the store owner and are visible only to them
(allowed_roles = []), like the deck itself. Listing documents are shared
(user_id NULL, allowed_roles ['*']), like the discovery tables.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.ingestion.chunker import TextChunker
from app.knowledge.builder import (
    KnowledgeDocument,
    ReviewRow,
    ThemeQuote,
    build_listing_document,
    build_product_document,
    chunk_document,
)
from app.models.document import Document, DocumentChunk

log = logging.getLogger("shopdeck.knowledge")

BATCH = 100


@dataclass
class SyncStats:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0
    chunks: int = 0
    embedding_failed: int = 0
    document_ids: list[str] = field(default_factory=list)

    def add(self, other: "SyncStats") -> None:
        for k in ("created", "updated", "unchanged", "deleted", "chunks", "embedding_failed"):
            setattr(self, k, getattr(self, k) + getattr(other, k))
        self.document_ids.extend(other.document_ids)

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("created", "updated", "unchanged", "deleted", "chunks", "embedding_failed")}


def _chunker() -> TextChunker:
    s = get_settings()
    return TextChunker(chunk_size=s.chunk_size, chunk_overlap=s.chunk_overlap)


def _embedder(embedder=None):
    if embedder is not None:
        return embedder
    from app.search.embeddings.factory import get_embedding_provider
    return get_embedding_provider()


# ------------------------------------------------------------------ writing

def _write(session: Session, items: list[tuple[UUID, KnowledgeDocument, UUID | None, list[str]]], *, key: str,
           embedder) -> SyncStats:
    """items: (source id, document, owner, allowed_roles), any order."""
    stats = SyncStats()
    if not items:
        return stats
    items = sorted(items, key=lambda t: str(t[0]))
    column = Document.product_id if key == "product_id" else Document.listing_id
    existing = dict(session.execute(select(column, Document.content_hash).where(column.in_([i[0] for i in items]))).all())

    model_id = embedder.model_id
    changed = []
    for source_id, doc, owner, roles in items:
        digest = doc.content_hash(model_id)
        if source_id in existing and existing[source_id] == digest:
            stats.unchanged += 1
            continue
        changed.append((source_id, doc, owner, roles, digest, chunk_document(doc, _chunker())))
    if not changed:
        return stats

    texts = [c.content for *_, chunks in changed for c in chunks]
    vectors: list | None
    try:
        vectors = embedder.embed_documents(texts) if texts else []
    except Exception as exc:  # noqa: BLE001 - embedding outage: keep lexical retrieval, retry next sync
        log.warning("embedding %d product chunks failed (%s); storing them without vectors", len(texts), exc)
        vectors = None
        stats.embedding_failed += len(changed)

    cursor = 0
    for source_id, doc, owner, roles, digest, chunks in changed:
        values = dict(
            user_id=owner, title=doc.title[:500], source_uri=doc.source_uri[:1000], doc_type=doc.doc_type,
            content=doc.content, metadata_json=doc.metadata, allowed_roles=roles, status="ready",
            source_kind=doc.source_kind, content_hash=digest if vectors is not None else None,
        )
        stmt = pg_insert(Document).values(id=uuid.uuid4(), **{key: source_id}, **values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[key], index_where=column.isnot(None),
            set_={**values, "updated_at": datetime.utcnow()},
        ).returning(Document.id, Document.created_at, Document.updated_at)
        row = session.execute(stmt).one()
        doc_id = row.id
        if source_id in existing:
            stats.updated += 1
        else:
            stats.created += 1
        session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == doc_id))
        for chunk in chunks:
            vec = vectors[cursor] if vectors is not None else None
            cursor += 1
            session.add(DocumentChunk(
                document_id=doc_id, chunk_index=chunk.chunk_index, content=chunk.content, char_start=chunk.char_start,
                char_end=chunk.char_end, metadata_json=chunk.metadata, embedding=vec,
                embedding_model=model_id if vec is not None else None,
            ))
        stats.chunks += len(chunks)
        stats.document_ids.append(str(doc_id))
    session.flush()
    return stats


# ------------------------------------------------------------------ catalogue products

def sync_product_documents(session: Session, product_ids: Iterable[UUID], *, embedder=None, commit: bool = True) -> SyncStats:
    """Create/refresh documents for these catalogue products; remove the
    documents of any that are no longer active."""
    from app.models.product import Product

    embedder = _embedder(embedder)
    ids = sorted(set(product_ids), key=str)
    total = SyncStats()
    for start in range(0, len(ids), BATCH):
        batch = ids[start:start + BATCH]
        products = session.execute(
            select(Product).options(selectinload(Product.variants), selectinload(Product.tags), selectinload(Product.store))
            .where(Product.id.in_(batch))
        ).scalars().all()
        active = [p for p in products if p.is_active]
        gone = [p.id for p in products if not p.is_active]
        stats = _write(session, [(p.id, build_product_document(p, p.store), p.store.user_id, []) for p in active],
                       key="product_id", embedder=embedder)
        if gone:
            stats.deleted += session.execute(
                delete(Document).where(Document.product_id.in_(gone)).execution_options(synchronize_session=False)
            ).rowcount
        if commit:
            session.commit()
        total.add(stats)
    return total


def sync_store_documents(session: Session, store_id: UUID, *, embedder=None) -> SyncStats:
    """Whole-store sync, run after a catalogue refresh commits."""
    from app.models.product import Product

    active = session.execute(select(Product.id).where(Product.store_id == store_id, Product.is_active.is_(True))).scalars().all()
    stats = sync_product_documents(session, active, embedder=embedder)
    inactive = select(Product.id).where(Product.store_id == store_id, Product.is_active.is_(False))
    stats.deleted += session.execute(
        delete(Document).where(Document.product_id.in_(inactive)).execution_options(synchronize_session=False)
    ).rowcount
    session.commit()
    log.info("knowledge sync store=%s %s", store_id, stats.to_dict())
    return stats


# ------------------------------------------------------------------ discovery listings

def sync_listing_documents(session: Session, listing_ids: Iterable[UUID], *, embedder=None, commit: bool = True) -> SyncStats:
    from app.discovery.categories.registry import get_registry
    from app.models.discovery import Listing, Retailer, Review, ReviewEvidence

    embedder = _embedder(embedder)
    registry = get_registry()
    ids = sorted(set(listing_ids), key=str)
    total = SyncStats()
    retailers = {r.id: r for r in session.execute(select(Retailer)).scalars()} if ids else {}
    for start in range(0, len(ids), BATCH):
        batch = ids[start:start + BATCH]
        listings = session.execute(select(Listing).options(selectinload(Listing.variants)).where(Listing.id.in_(batch))).scalars().all()
        reviews: dict[UUID, list[ReviewRow]] = {}
        for r in session.execute(
            select(Review).where(Review.listing_id.in_(batch)).order_by(Review.listing_id, Review.reviewed_at.desc().nullslast(), Review.id)
        ).scalars():
            reviews.setdefault(r.listing_id, []).append(
                ReviewRow(rating=r.rating, title=r.title, body=r.body, verified_purchase=r.verified_purchase,
                          reviewed_at=r.reviewed_at, flags=list(r.flags or [])))
        themes: dict[UUID, list[ThemeQuote]] = {}
        for e in session.execute(
            select(ReviewEvidence).where(ReviewEvidence.listing_id.in_(batch)).order_by(ReviewEvidence.listing_id, ReviewEvidence.id)
        ).scalars():
            themes.setdefault(e.listing_id, []).append(ThemeQuote(theme_key=e.theme_key, polarity=e.polarity, quote=e.quote))
        items = []
        for l in listings:
            spec = registry.maybe(l.category_key)
            doc = build_listing_document(
                l, retailers.get(l.retailer_id), category_label=spec.label if spec else None,
                labels={a.key: a.label for a in spec.attributes} if spec else None,
                reviews=reviews.get(l.id, []), themes=themes.get(l.id, []),
            )
            items.append((l.id, doc, None, ["*"]))
        stats = _write(session, items, key="listing_id", embedder=embedder)
        if commit:
            session.commit()
        total.add(stats)
    return total


# ------------------------------------------------------------------ queueing

def queue_listing_sync(session: Session, listing_ids: Iterable[UUID], *, user_id: UUID, reason: str) -> None:
    """Enqueue (inside the caller's transaction) a durable sync job."""
    import hashlib

    from app.jobs import queue

    ids = sorted({str(i) for i in listing_ids})
    if not ids:
        return
    key = hashlib.sha1(",".join(ids).encode()).hexdigest()[:24]
    queue.enqueue(session, job_type="knowledge_sync_listings", user_id=user_id, payload={"listing_ids": ids},
                  idempotency_key=f"knowledge:listings:{key}:{reason}", commit=False)


def queue_store_sync(session: Session, *, store_id: UUID, user_id: UUID, run_id: UUID) -> None:
    from app.jobs import queue

    queue.enqueue(session, job_type="knowledge_sync_store", user_id=user_id, payload={"store_id": str(store_id)},
                  idempotency_key=f"knowledge:store:{store_id}:{run_id}", resource_id=str(store_id), commit=False)
