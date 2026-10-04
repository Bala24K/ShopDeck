"""
Document Ingestion & Management Service.
Handles document extraction, semantic chunking, vector embedding generation,
and database persistence with audit trails.
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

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
    Background worker task: runs end-to-end ingestion pipeline in a separate DB session,
    updating the Job status and progress.
    """
    db = SessionLocal()
    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        db.close()
        return

    try:
        job.status = "processing"
        job.progress = 10
        db.commit()

        connector = get_document_connector(filename)
        norm_doc = connector.extract(
            content_bytes,
            filename=filename,
            source_uri=filename,
            extra_metadata=extra_metadata,
        )
        job.progress = 40
        db.commit()

        doc_title = title or norm_doc.title or filename
        roles = allowed_roles if allowed_roles is not None else ["*"]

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

        job.resource_id = str(doc.id)
        job.progress = 60
        db.commit()

        # Batch embed
        embedding_provider = get_embedding_provider()
        chunk_texts = [c.content for c in norm_doc.chunks]
        embeddings = embedding_provider.embed_documents(chunk_texts) if chunk_texts else []
        job.progress = 80
        db.commit()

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
            )
            db.add(db_chunk)

        doc.status = "ready"
        job.status = "completed"
        job.progress = 100
        job.result_json = {
            "document_id": str(doc.id),
            "title": doc.title,
            "chunks_count": len(norm_doc.chunks),
            "doc_type": doc.doc_type,
        }
        db.commit()

        log_audit_event(
            db,
            action="INGEST_ASYNC",
            resource_type="document",
            resource_id=str(doc.id),
            user_id=user_id,
            details={
                "job_id": str(job_id),
                "filename": filename,
                "chunk_count": len(norm_doc.chunks),
            },
        )

    except Exception as exc:
        db.rollback()
        logger.exception("Failed to process document job %s: %s", job_id, exc)
        job.status = "failed"
        job.error_message = str(exc)
        db.commit()
    finally:
        db.close()
