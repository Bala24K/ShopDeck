"""
Document Ingestion & Management Service.
Handles document extraction, semantic chunking, vector embedding generation,
and database persistence with audit trails.
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy import text, update
from sqlalchemy.orm import Session

from app.database.session import SessionLocal
from app.ingestion.base import NormalizedDocument
from app.ingestion.factory import get_document_connector
from app.models.document import Document, DocumentChunk
from app.models.job import Job
from app.search.embeddings.factory import get_embedding_provider
from app.services.audit_service import log_audit_event

logger = logging.getLogger("shopdeck.documents")


def ingest_document_synchronous(
    db: Session,
    *,
    user_id: UUID,
    filename: str,
    content_bytes: bytes,
    title: str | None = None,
    allowed_roles: list[str] | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> Document:
    """
    Parses, chunks, embeds, and stores a document synchronously.
    """
    connector = get_document_connector(filename)
    norm_doc: NormalizedDocument = connector.extract(
        content_bytes,
        filename=filename,
        source_uri=filename,
        extra_metadata=extra_metadata,
    )

    doc_title = title or norm_doc.title or filename
    roles = allowed_roles if allowed_roles is not None else ["*"]

    # 1. Create Document row
    doc = Document(
        user_id=user_id,
        title=doc_title,
        source_uri=norm_doc.source_uri,
        doc_type=norm_doc.doc_type,
        content=norm_doc.content,
        metadata_json=norm_doc.metadata,
        allowed_roles=roles,
        status="processing",
    )
    db.add(doc)
    db.flush()

    # 2. Generate embeddings for chunks
    embedding_provider = get_embedding_provider()
    chunk_texts = [c.content for c in norm_doc.chunks]
    embeddings = embedding_provider.embed_documents(chunk_texts) if chunk_texts else []

    # 3. Store chunks
    for idx, chunk in enumerate(norm_doc.chunks):
        emb = embeddings[idx] if idx < len(embeddings) else None
        db_chunk = DocumentChunk(
            document_id=doc.id,
            chunk_index=chunk.chunk_index,
            content=chunk.content,
            char_start=chunk.char_start,
            char_end=chunk.char_end,
            page_number=chunk.page_number,
            metadata_json=chunk.metadata,
            embedding=emb,
            embedding_model=embedding_provider.model_id if emb is not None else None,
        )
        db.add(db_chunk)

    doc.status = "ready"
    db.commit()
    db.refresh(doc)

    log_audit_event(
        db,
        action="INGEST",
        resource_type="document",
        resource_id=str(doc.id),
        user_id=user_id,
        details={
            "filename": filename,
            "doc_type": doc.doc_type,
            "chunk_count": len(norm_doc.chunks),
            "char_count": len(norm_doc.content),
            "allowed_roles": roles,
        },
    )

    return doc


def ingest_document_for_job(
    lease,
    *,
    user_id: UUID,
    filename: str,
    content_bytes: bytes,
    title: str | None = None,
    allowed_roles: list[str] | None = None,
    extra_metadata: dict[str, Any] | None = None,
    session_factory=SessionLocal,
) -> dict:
    """
    Job handler body for document ingestion (worker and in-process paths).

    Safe to run more than once: parsing and embedding have no side effects,
    and the Document, its chunks AND the job's fenced `completed` transition
    are written in ONE transaction. So:
      * a document is never visible before it is fully persisted (it is
        inserted already 'ready', inside the transaction that adds its chunks);
      * a crash or error at any point leaves no document behind (no orphans);
      * if this attempt lost its lease (another worker reclaimed the job), the
        completion update matches nothing, LeaseLost is raised and the whole
        transaction — document included — is rolled back. Only one attempt can
        ever commit a document for a given job.
    Permanent input problems raise PermanentJobError (not retried).
    """
    from app.ingestion.base import IngestionError
    from app.jobs import queue

    def progress(pct: int) -> None:
        with session_factory() as s:
            queue.set_progress(s, lease, pct)

    try:
        connector = get_document_connector(filename)
        norm_doc = connector.extract(content_bytes, filename=filename, source_uri=filename, extra_metadata=extra_metadata)
    except IngestionError as exc:  # includes UnsupportedDocumentError
        raise queue.PermanentJobError(str(exc)) from exc
    progress(40)

    embedding_provider = get_embedding_provider()
    chunk_texts = [c.content for c in norm_doc.chunks]
    embeddings = embedding_provider.embed_documents(chunk_texts) if chunk_texts else []
    progress(70)

    roles = allowed_roles if allowed_roles is not None else ["*"]
    session = session_factory()
    try:
        doc = Document(
            user_id=user_id,
            title=title or norm_doc.title or filename,
            source_uri=norm_doc.source_uri,
            doc_type=norm_doc.doc_type,
            content=norm_doc.content,
            metadata_json=norm_doc.metadata,
            allowed_roles=roles,
            status="ready",
        )
        session.add(doc)
        session.flush()
        for idx, chunk in enumerate(norm_doc.chunks):
            session.add(DocumentChunk(
                document_id=doc.id,
                chunk_index=chunk.chunk_index,
                content=chunk.content,
                char_start=chunk.char_start,
                char_end=chunk.char_end,
                page_number=chunk.page_number,
                metadata_json=chunk.metadata,
                embedding=embeddings[idx] if idx < len(embeddings) else None,
                embedding_model=embedding_provider.model_id if idx < len(embeddings) else None,
            ))
        session.flush()
        result = {"document_id": str(doc.id), "title": doc.title, "chunks_count": len(norm_doc.chunks), "doc_type": doc.doc_type}
        queue.complete(session, lease, result=result, resource_id=str(doc.id))
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()

    with session_factory() as s:
        log_audit_event(
            s, action="INGEST_ASYNC", resource_type="document", resource_id=result["document_id"], user_id=user_id,
            details={"job_id": str(lease.job_id), "filename": filename, "chunk_count": result["chunks_count"], "attempt": lease.attempt},
        )
    return result


def process_document_job_in_background(
    job_id: UUID,
    user_id: UUID,
    filename: str,
    content_bytes: bytes,
    title: str | None = None,
    allowed_roles: list[str] | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> None:
    """
    Runs one document-ingestion job in the *current* process, with the same
    handler, lease fencing and failure classification the worker uses. The
    production path is the worker (`python -m app.worker`) reading the job's
    stored payload; this entry point exists for callers that already hold
    the bytes and a job row (tests, scripts).
    """
    from app.jobs import queue

    worker_id = f"inprocess:{queue.new_worker_id()}"
    with SessionLocal() as s:
        outcome = s.execute(
            update(Job).where(Job.id == job_id, Job.status == "pending").values(
                status="processing", attempts=Job.attempts + 1, locked_by=worker_id,
                locked_at=queue.DB_NOW, started_at=queue.DB_NOW,
                lease_expires_at=text(f"timezone('utc', now()) + interval '{int(queue.settings.job_lease_seconds)} seconds'"),
            ).returning(Job.attempts, Job.max_attempts, Job.job_type)
        ).one_or_none()
        s.commit()
    if outcome is None:
        return  # missing, or already claimed elsewhere
    lease = queue.Lease(job_id=job_id, job_type=outcome.job_type, user_id=user_id, worker_id=worker_id,
                        attempt=outcome.attempts, max_attempts=outcome.max_attempts, payload={})
    try:
        ingest_document_for_job(lease, user_id=user_id, filename=filename, content_bytes=content_bytes,
                                title=title, allowed_roles=allowed_roles, extra_metadata=extra_metadata)
    except queue.LeaseLost:
        logger.warning("Document job %s lost its lease; another worker owns it", job_id)
    except queue.PermanentJobError as exc:
        logger.warning("Document job %s failed permanently: %s", job_id, exc)
        with SessionLocal() as s:
            queue.fail(s, lease, exc, permanent=True)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Document job %s attempt %s failed", job_id, lease.attempt)
        with SessionLocal() as s:
            queue.fail(s, lease, exc, permanent=False)
