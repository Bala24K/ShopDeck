"""
REST API endpoints for document ingestion, management, and status tracking.
"""
from __future__ import annotations

import uuid
from typing import Any
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.document import Document
from app.models.job import Job
from app.models.user import User
from app.security.auth import get_current_user_optional
from app.services.audit_service import log_audit_event
from app.services.document_service import (
    ingest_document_synchronous,
    process_document_job_in_background,
)

router = APIRouter(prefix="/documents", tags=["documents"])


class IngestTextRequest(BaseModel):
    title: str
    content: str
    filename: str = "document.txt"
    allowed_roles: list[str] | None = None
    metadata: dict[str, Any] | None = None
    sync: bool = False


@router.post("/upload", status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    background_tasks: BackgroundTasks,
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(None),
    allowed_roles: str = Form("*"),  # Comma-separated or "*"
    sync: bool = Form(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """
    Ingests a document (TXT, Markdown, PDF, etc.).
    By default runs asynchronously via background worker, returning a Job ID for non-blocking polling.
    """
    content_bytes = await file.read()
    filename = file.filename or "uploaded_document"
    doc_title = title or filename

    roles_list = [r.strip() for r in allowed_roles.split(",") if r.strip()]
    if not roles_list:
        roles_list = ["*"]

    if sync:
        doc = ingest_document_synchronous(
            db,
            user_id=current_user.id,
            filename=filename,
            content_bytes=content_bytes,
            title=doc_title,
            allowed_roles=roles_list,
        )
        return {
            "status": "ready",
            "document_id": str(doc.id),
            "title": doc.title,
            "chunks_count": len(doc.chunks),
        }

    # Asynchronous job creation
    job = Job(
        user_id=current_user.id,
        job_type="document_ingestion",
        status="pending",
        progress=0,
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    background_tasks.add_task(
        process_document_job_in_background,
        job_id=job.id,
        user_id=current_user.id,
        filename=filename,
        content_bytes=content_bytes,
        title=doc_title,
        allowed_roles=roles_list,
    )

    return {
        "status": "pending",
        "job_id": str(job.id),
        "message": "Document accepted for asynchronous ingestion. Poll GET /jobs/{id} for progress.",
    }


@router.post("/ingest-text", status_code=status.HTTP_202_ACCEPTED)
def ingest_raw_text(
    payload: IngestTextRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """
    Accepts raw text or markdown payloads for programmatic ingestion.
    """
    content_bytes = payload.content.encode("utf-8")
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

    job = Job(
        user_id=current_user.id,
        job_type="text_ingestion",
        status="pending",
        progress=0,
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    background_tasks.add_task(
        process_document_job_in_background,
        job_id=job.id,
        user_id=current_user.id,
        filename=payload.filename,
        content_bytes=content_bytes,
        title=payload.title,
        allowed_roles=roles,
        extra_metadata=payload.metadata,
    )

    return {
        "status": "pending",
        "job_id": str(job.id),
        "message": "Text accepted for asynchronous ingestion.",
    }


@router.get("")
def list_documents(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_optional),
):
    """Lists documents accessible to the requesting user."""
    user_role = getattr(current_user, "role", "user") or "user"
    if user_role == "admin":
        docs = db.query(Document).all()
    else:
        docs = (
            db.query(Document)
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
