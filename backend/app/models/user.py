import uuid
from datetime import datetime

from sqlalchemy import Column, String, DateTime
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.database.session import Base


class User(Base):
    """
    Deliberately minimal for V1. ShopDeck is a personal tool, not a
    multi-tenant SaaS — there's no auth flow yet, just a stable owner
    record everything else hangs off of, so the schema doesn't need to
    change shape when real accounts/auth are added later.
    """
    __tablename__ = "users"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email = Column(String(255), unique=True, nullable=False)
    hashed_password = Column(String(255), nullable=True)
    role = Column(String(50), default="user", server_default="user", nullable=False)  # "admin", "researcher", "user"
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    stores = relationship("Store", back_populates="user", cascade="all, delete-orphan")
    saved_products = relationship("SavedProduct", back_populates="user", cascade="all, delete-orphan")
    alerts = relationship("Alert", back_populates="user", cascade="all, delete-orphan")
    documents = relationship("Document", back_populates="user", cascade="all, delete-orphan")
    audit_logs = relationship("AuditLog", back_populates="user")
    jobs = relationship("Job", back_populates="user", cascade="all, delete-orphan")
