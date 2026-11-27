"""
REST API endpoints for document ingestion, management, and status tracking.

Asynchronous ingestion goes through the durable job queue: the uploaded
bytes are stored with the job and processed by a worker process. The
document only appears (already 'ready') when the job commits.
"""
from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    UploadFile,
    status,
)
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.session import get_db
from app.jobs import queue
from app.models.document import Document
from app.models.user import User
from app.security.auth import get_current_user_optional
from app.services.audit_service import log_audit_event
from app.services.document_service import ingest_document_synchronous

settings = get_settings()
router = APIRouter(prefix="/documents", tags=["documents"])


class IngestTextRequest(BaseModel):
    title: str
    content: str
    filename: str = "document.txt"
    allowed_roles: list[str] | None = None
    metadata: dict[str, Any] | None = None
    sync: bool = False


def _idempotency_key(user_id, client_key: str | None, *parts: bytes | str) -> str:
    """Client-supplied Idempotency-Key wins; otherwise the content itself is
    the key, so resubmitting the same upload while it is still queued or
    running returns the existing job instead of ingesting it twice."""
    if client_key:
        return f"doc:{user_id}:client:{client_key[:128]}"
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part if isinstance(part, bytes) else part.encode("utf-8"))
        digest.update(b"\x00")
    return f"doc:{user_id}:sha256:{digest.hexdigest()}"


def _enqueue_ingestion(db: Session, *, job_type: str, user: User, content: bytes, filename: str, title: str | None,
                       roles: list[str], metadata: dict | None, client_key: str | None) -> dict:
    job, created = queue.enqueue(
        db, job_type=job_type, user_id=user.id,
        payload={"filename": filename, "title": title, "allowed_roles": roles, "metadata": metadata},
        payload_blob=content,
        idempotency_key=_idempotency_key(user.id, client_key, content, filename, title or "", ",".join(roles)),
    )
    return {
        "status": "pending",
        "job_id": str(job.id),
        "deduplicated": not created,
        "message": "Accepted for asynchronous ingestion. Poll GET /jobs/{id} for progress.",
    }


async def _read_capped(file: UploadFile) -> bytes:
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail=f"File exceeds the {settings.max_upload_bytes} byte upload limit")
    return data


@router.post("/upload", status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    file: UploadFile = File(...),
    title: str = Form(None),
    allowed_roles: str = Form("*"),  # Comma-separated or "*"
    sync: bool = Form(False),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """
    Ingests a document (TXT, Markdown, PDF, etc.). By default it is queued for
    a worker and a job id is returned. Blocking DB and parsing work runs in the
    thread pool, never on the event loop.
    """
    content_bytes = await _read_capped(file)
    filename = file.filename or "uploaded_document"
    doc_title = title or filename
    roles_list = [r.strip() for r in allowed_roles.split(",") if r.strip()] or ["*"]

    if sync:
        doc = await run_in_threadpool(
            ingest_document_synchronous, db, user_id=current_user.id, filename=filename,
            content_bytes=content_bytes, title=doc_title, allowed_roles=roles_list,
        )
        return {"status": "ready", "document_id": str(doc.id), "title": doc.title, "chunks_count": len(doc.chunks)}

    return await run_in_threadpool(
        _enqueue_ingestion, db, job_type="document_ingestion", user=current_user, content=content_bytes,
        filename=filename, title=doc_title, roles=roles_list, metadata=None, client_key=idempotency_key,
    )


@router.post("/ingest-text", status_code=status.HTTP_202_ACCEPTED)
def ingest_raw_text(
    payload: IngestTextRequest,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """
    Accepts raw text or markdown payloads for programmatic ingestion.
    """
    content_bytes = payload.content.encode("utf-8")
    if len(content_bytes) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail=f"Content exceeds the {settings.max_upload_bytes} byte limit")
    roles = payload.allowed_roles or ["*"]

    if payload.sync:
        doc = ingest_document_synchronous(
            db,
            user_id=current_user.id,
            filename=payload.filename,
            content_bytes=content_bytes,
            title=payload.title,
            allowed_roles=roles,
            extra_metadata=payload.metadata,
        )
        return {
            "status": "ready",
            "document_id": str(doc.id),
            "title": doc.title,
            "chunks_count": len(doc.chunks),
        }

    return _enqueue_ingestion(
        db, job_type="text_ingestion", user=current_user, content=content_bytes, filename=payload.filename,
        title=payload.title, roles=roles, metadata=payload.metadata, client_key=idempotency_key,
    )


@router.get("")
def list_documents(
    source_kind: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """Lists documents accessible to the requesting user. `source_kind`
    filters to upload | catalogue_product | discovery_listing."""
    user_role = getattr(current_user, "role", "user") or "user"
    query = db.query(Document)
    if source_kind:
        query = query.filter(Document.source_kind == source_kind)
    if user_role == "admin":
        docs = query.all()
    else:
        docs = (
            query
            .filter(
                (Document.user_id == current_user.id)
                | (Document.allowed_roles.any(user_role))
                | (Document.allowed_roles.any("*"))
            )
            .all()
        )

    return [
        {
            "id": str(d.id),
            "title": d.title,
            "doc_type": d.doc_type,
            "status": d.status,
            "chunk_count": len(d.chunks),
            "allowed_roles": d.allowed_roles,
            "created_at": d.created_at.isoformat(),
            "source_kind": d.source_kind,
            "source_uri": d.source_uri if d.source_kind != "upload" else None,
            "product_id": str(d.product_id) if d.product_id else None,
            "listing_id": str(d.listing_id) if d.listing_id else None,
        }
        for d in docs
    ]


@router.get("/{document_id}")
def get_document(
    document_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """Fetches document details if user has permission."""
    doc = db.query(Document).filter(Document.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    user_role = getattr(current_user, "role", "user") or "user"
    if user_role != "admin" and doc.user_id != current_user.id:
        if "*" not in doc.allowed_roles and user_role not in doc.allowed_roles:
            raise HTTPException(status_code=403, detail="Access denied to this document")

    return {
        "id": str(doc.id),
        "title": doc.title,
        "doc_type": doc.doc_type,
        "source_uri": doc.source_uri,
        "status": doc.status,
        "metadata": doc.metadata_json,
        "allowed_roles": doc.allowed_roles,
        "chunk_count": len(doc.chunks),
        "created_at": doc.created_at.isoformat(),
        "source_kind": doc.source_kind,
        "product_id": str(doc.product_id) if doc.product_id else None,
        "listing_id": str(doc.listing_id) if doc.listing_id else None,
    }


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(
    document_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """Deletes document and cascades to chunks."""
    doc = db.query(Document).filter(Document.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    user_role = getattr(current_user, "role", "user") or "user"
    if user_role != "admin" and doc.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Permission denied to delete this document")
    if doc.source_kind != "upload":
        raise HTTPException(
            status_code=409,
            detail="This document is generated from product data and is rebuilt automatically; "
                   "remove the store (or the product) instead.",
        )

    db.delete(doc)
    db.commit()

    log_audit_event(
        db,
        action="DOCUMENT_DELETE",
        resource_type="document",
        resource_id=str(document_id),
        user_id=current_user.id,
    )
    return None
