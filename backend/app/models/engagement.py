import enum
import uuid
from datetime import datetime

from sqlalchemy import Column, String, DateTime, ForeignKey, Boolean, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.database.session import Base


class SavedProduct(Base):
    __tablename__ = "saved_products"
    __table_args__ = (UniqueConstraint("user_id", "product_id", name="uq_saved_user_product"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    product_id = Column(UUID(as_uuid=True), ForeignKey("products.id"), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    user = relationship("User", back_populates="saved_products")
    product = relationship("Product", back_populates="saved_by")


class AlertCondition(str, enum.Enum):
    BACK_IN_STOCK = "back_in_stock"  # V1: out_of_stock -> in_stock transition on a cataloged product
    # NEW_MATCHING_LISTING is intentionally not implemented in V1 — it needs
    # background/periodic refresh plus a stored standing query, which is a
    # V2 feature (see docs/architecture.md). Keeping the enum here documents
    # the intended extension point without half-implementing it.


class Alert(Base):
    __tablename__ = "alerts"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    product_id = Column(UUID(as_uuid=True), ForeignKey("products.id"), nullable=False)

    condition = Column(String(50), nullable=False, default=AlertCondition.BACK_IN_STOCK.value)
    email = Column(String(255), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    triggered_at = Column(DateTime, nullable=True)  # set once fired; a fired alert auto-disables

    user = relationship("User", back_populates="alerts")
    product = relationship("Product", back_populates="alerts")
