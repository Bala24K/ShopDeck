import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Column, String, DateTime, Numeric, Text, ForeignKey, Boolean,
    UniqueConstraint, Table, ARRAY, Float,
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from pgvector.sqlalchemy import Vector

from app.database.session import Base


class Availability(str, enum.Enum):
    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"
    UNKNOWN = "unknown"


product_tags = Table(
    "product_tags",
    Base.metadata,
    Column("product_id", UUID(as_uuid=True), ForeignKey("products.id"), primary_key=True),
    Column("tag_id", UUID(as_uuid=True), ForeignKey("tags.id"), primary_key=True),
)


class Tag(Base):
    __tablename__ = "tags"
    __table_args__ = (UniqueConstraint("name", name="uq_tag_name"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(100), nullable=False, index=True)

    products = relationship("Product", secondary=product_tags, back_populates="tags")


class Product(Base):
    """
    A normalized product, independent of which connector produced it.
    This is the contract every StoreConnector must satisfy — search,
    ranking, and the frontend only ever see this shape, never raw
    store-specific data.
    """
    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint("store_id", "source_id", name="uq_product_store_source"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    store_id = Column(UUID(as_uuid=True), ForeignKey("stores.id"), nullable=False)

    # Identity within the source store — used to detect "is this the same
    # product on re-parse" so refreshes update rather than duplicate.
    source_id = Column(String(255), nullable=False)

    name = Column(String(500), nullable=False)
    description = Column(Text, nullable=True)
    brand = Column(String(255), nullable=True)

    price = Column(Numeric(10, 2), nullable=True)
    currency = Column(String(8), nullable=True)

    images = Column(ARRAY(Text), nullable=False, default=list)
    original_url = Column(Text, nullable=False)  # always the canonical link back to the merchant

    availability = Column(String(20), nullable=False, default=Availability.UNKNOWN.value)

    # Free-form structured attributes a connector couldn't normalize into
    # first-class columns (size charts, materials, etc.) — kept so nothing
    # is silently dropped, without forcing a schema migration per store type.
    raw_attributes = Column(JSONB, nullable=True)

    # Semantic search vector, computed on ingest (see app/search/semantic.py).
    # pgvector column with an HNSW cosine index (migration e7a9c1d3f5b6).
    # Also present in the table but not mapped: search_tsv (generated tsvector).
    embedding = Column(Vector(256), nullable=True)

    is_active = Column(Boolean, nullable=False, default=True)  # false = absent from the last *complete* refresh

    # StoreRefresh.id of the last refresh run that saw this product. A
    # complete run deactivates `last_seen_run_id IS DISTINCT FROM <run>`
    # (NULL for rows predating run tracking). Not a FK: it's a run marker,
    # and refresh history may be pruned independently of products.
    last_seen_run_id = Column(UUID(as_uuid=True), nullable=True)

    # sha256 of the normalized product (incl. variants, tags, embedding model).
    # Equal hash on re-ingest => nothing to rewrite (see store_service._prepare).
    content_hash = Column(String(64), nullable=True)
    embedding_model = Column(String(100), nullable=True)  # which model produced `embedding`

    first_seen = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_seen = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_updated = Column(DateTime, default=datetime.utcnow, nullable=False)

    store = relationship("Store", back_populates="products")
    variants = relationship("ProductVariant", back_populates="product", cascade="all, delete-orphan")
    tags = relationship("Tag", secondary=product_tags, back_populates="products")
    saved_by = relationship("SavedProduct", back_populates="product", cascade="all, delete-orphan")
    alerts = relationship("Alert", back_populates="product", cascade="all, delete-orphan")


class ProductVariant(Base):
    """Size/color/etc. variants. Kept separate from Product so a product
    with 8 size variants isn't 8 near-duplicate search results."""
    __tablename__ = "product_variants"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    product_id = Column(UUID(as_uuid=True), ForeignKey("products.id"), nullable=False)

    label = Column(String(255), nullable=False)   # e.g. "Large / Black"
    size = Column(String(50), nullable=True)
    color = Column(String(50), nullable=True)
    price = Column(Numeric(10, 2), nullable=True)
    availability = Column(String(20), nullable=False, default=Availability.UNKNOWN.value)
    source_variant_id = Column(String(255), nullable=True)

    product = relationship("Product", back_populates="variants")
