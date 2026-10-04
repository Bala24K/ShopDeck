import uuid
from datetime import datetime

from sqlalchemy import Column, String, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship

from app.database.session import Base


class AuditLog(Base):
    """
    Structured audit logging for enterprise compliance and security tracing.
    Guarantees that sensitive credentials or raw proprietary content are never logged,
    while recording who performed what action, when, and operational metrics (e.g. latency, chunk count).
    """
    __tablename__ = "audit_logs"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)

    action = Column(String(100), nullable=False, index=True)  # INGEST, SEARCH, RAG_QUERY, DELETE, AUTH
    resource_type = Column(String(100), nullable=False)        # document, search, rag, user
    resource_id = Column(String(255), nullable=True)

    # Redacted metadata (e.g. query length, result count, model used, latency_ms)
    details = Column(JSONB, nullable=False, default=dict)
    ip_address = Column(String(50), nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)

    user = relationship("User", back_populates="audit_logs")
