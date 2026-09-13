import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Column, String, DateTime, Integer, Enum, ForeignKey, Text, UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.database.session import Base


class StoreStatus(str, enum.Enum):
    PENDING = "pending"        # just added, not parsed yet
    CONNECTING = "connecting"  # confirming the store is reachable
    SCANNING = "scanning"      # connector confirmed, about to fetch its catalogue
    PARSING = "parsing"        # fetching + normalizing raw store data
    NORMALIZING = "normalizing"  # raw data converted to NormalizedProduct, preparing to store
    INDEXING = "indexing"      # writing normalized products into Postgres
    READY = "ready"            # successfully indexed at least once
    DEGRADED = "degraded"      # was ready, latest refresh failed — stale data still served
    FAILED = "failed"          # never successfully parsed


class ConnectorType(str, enum.Enum):
    JSONLD = "jsonld"          # schema.org Product JSON-LD (Shopify, WooCommerce, many others)
    SHOPIFY_JSON = "shopify_json"  # /products.json endpoint
    GENERIC_HTML = "generic_html"  # heuristic fallback
    GITHUB = "github"          # GitHub user/org repos — the Developer Deck proof-of-concept connector


class SourceKind(str, enum.Enum):
    """
    What vertical this source belongs to. Derived automatically from
    which connector matched the URL (see store_service.add_store) — the
    person doesn't pick a "deck type" up front, the source itself decides.

    ShopDeck's core loop (parse -> normalize -> store -> index -> search
    -> hand off to the original source) doesn't change per kind; `kind`
    exists purely so the UI can adapt small things like which field to
    show in place of "price" for a source type that doesn't have one.
    """
    SHOPPING = "shopping"
    DEVELOPER = "developer"


class Store(Base):
    __tablename__ = "stores"
    __table_args__ = (UniqueConstraint("user_id", "domain", name="uq_store_user_domain"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)

    name = Column(String(255), nullable=False)
    url = Column(Text, nullable=False)
    domain = Column(String(255), nullable=False, index=True)
    logo_url = Column(Text, nullable=True)
    banner_url = Column(Text, nullable=True)
    accent_color = Column(String(9), nullable=True)  # hex, e.g. "#B49CE8" — theme-color if the store sets one, else a deterministic pastel derived from the domain

    connector_type = Column(Enum(ConnectorType), nullable=False, default=ConnectorType.JSONLD)
    kind = Column(Enum(SourceKind), nullable=False, default=SourceKind.SHOPPING)
    status = Column(Enum(StoreStatus), nullable=False, default=StoreStatus.PENDING)
    status_detail = Column(Text, nullable=True)  # human-readable last message, incl. error text

    product_count = Column(Integer, nullable=False, default=0)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_refresh_started_at = Column(DateTime, nullable=True)
    last_refresh_succeeded_at = Column(DateTime, nullable=True)

    user = relationship("User", back_populates="stores")
    products = relationship("Product", back_populates="store", cascade="all, delete-orphan")
    refreshes = relationship("StoreRefresh", back_populates="store", cascade="all, delete-orphan")


class RefreshResult(str, enum.Enum):
    SUCCESS = "success"
    PARTIAL = "partial"   # some products failed to parse but store still usable
    FAILED = "failed"


class StoreRefresh(Base):
    """Audit trail of every refresh attempt — this is what powers the
    per-store status shown during 'Updating your deck...' and lets us
    tell 'temporarily unavailable' apart from 'never worked'."""
    __tablename__ = "store_refreshes"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    store_id = Column(UUID(as_uuid=True), ForeignKey("stores.id"), nullable=False)

    started_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    finished_at = Column(DateTime, nullable=True)
    result = Column(Enum(RefreshResult), nullable=True)
    products_found = Column(Integer, nullable=True)
    products_updated = Column(Integer, nullable=True)
    error_message = Column(Text, nullable=True)

    store = relationship("Store", back_populates="refreshes")
