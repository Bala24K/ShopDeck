import uuid
from datetime import datetime

from sqlalchemy import (
    Column, String, DateTime, Text, ForeignKey, Integer, Index
)
from sqlalchemy.dialects.postgresql import UUID, JSONB, ARRAY
from sqlalchemy.orm import relationship
from pgvector.sqlalchemy import Vector

from app.database.session import Base

EMBEDDING_DIM = 256


class Document(Base):
    """
    Enterprise document model for ingested unstructured and semi-structured content.
    Tracks provenance, access permissions (RBAC), parsing status, and metadata.
    """
    __tablename__ = "documents"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # NULL only for shared, generated listing documents (see source_kind).
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=True)

    # Where the document came from. Uploads are written by people; the other
    # two are generated from product data by app/knowledge and kept in sync
    # with their source row (migration a3c5e7f9b1d2).
    source_kind = Column(String(30), nullable=False, default="upload", server_default="upload")
    product_id = Column(UUID(as_uuid=True), ForeignKey("products.id", ondelete="CASCADE"), nullable=True)
    listing_id = Column(UUID(as_uuid=True), ForeignKey("listings.id", ondelete="CASCADE"), nullable=True)
    content_hash = Column(String(64), nullable=True)  # generated docs: content + builder version + embedding model

    title = Column(String(500), nullable=False)
    source_uri = Column(String(1000), nullable=False)
    doc_type = Column(String(50), nullable=False)  # "txt", "pdf", "markdown", etc.
    content = Column(Text, nullable=False)
    metadata_json = Column(JSONB, nullable=False, default=dict)

    # RBAC permissions: list of roles or specific user permissions allowed to retrieve this doc.
    # ["*"] indicates accessible to any authenticated role.
    allowed_roles = Column(ARRAY(String), nullable=False, default=lambda: ["*"])

    status = Column(String(50), nullable=False, default="pending")  # pending, processing, ready, failed
    status_detail = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    user = relationship("User", back_populates="documents")
    chunks = relationship("DocumentChunk", back_populates="document", cascade="all, delete-orphan", order_by="DocumentChunk.chunk_index")


class DocumentChunk(Base):
    """
    Semantically partitioned text chunk with pgvector embedding and source tracking.
    """
    __tablename__ = "document_chunks"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id = Column(UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)

    chunk_index = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    char_start = Column(Integer, nullable=True)
    char_end = Column(Integer, nullable=True)
    page_number = Column(Integer, nullable=True)

    metadata_json = Column(JSONB, nullable=False, default=dict)

    # pgvector embedding for semantic retrieval
    embedding = Column(Vector(EMBEDDING_DIM), nullable=True)
    embedding_model = Column(String(100), nullable=True)  # provider.model_id; NULL = legacy (pre-tracking)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    document = relationship("Document", back_populates="chunks")


# Index for vector similarity search using ivfflat or hnsw (or plain vector operations)
Index("ix_document_chunks_document_id", DocumentChunk.document_id)
