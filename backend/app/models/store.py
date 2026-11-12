import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Column, String, DateTime, Integer, Enum, ForeignKey, Text, UniqueConstraint, Boolean,
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship

from app.database.session import Base


class StoreStatus(str, enum.Enum):
    PENDING = "pending"        # just added, not parsed yet
    CONNECTING = "connecting"  # confirming the store is reachable
    SCANNING = "scanning"      # connector confirmed, about to fetch its catalogue
    PARSING = "parsing"        # fetching + normalizing raw store data
    NORMALIZING = "normalizing"  # raw data converted to NormalizedProduct, preparing to store
    INDEXING = "indexing"      # writing normalized products into Postgres
    READY = "ready"            # latest refresh was a complete, committed success
    DEGRADED = "degraded"      # has an active catalogue, but the latest refresh failed or was partial — data may be stale
    FAILED = "failed"          # latest refresh failed and there is no active catalogue to serve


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

    # Fencing token: the StoreRefresh.id currently allowed to write this
    # store's catalogue, or NULL when no refresh holds the claim. Every
    # status update and the catalogue transaction check it, so a refresh
    # that was presumed dead and taken over can't overwrite the newer run.
    # Deliberately not a foreign key (stores <-> store_refreshes would be
    # circular and complicate cascading deletes).
    current_refresh_id = Column(UUID(as_uuid=True), nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_refresh_started_at = Column(DateTime, nullable=True)
    last_refresh_succeeded_at = Column(DateTime, nullable=True)

    user = relationship("User", back_populates="stores")
    products = relationship("Product", back_populates="store", cascade="all, delete-orphan")
    refreshes = relationship("StoreRefresh", back_populates="store", cascade="all, delete-orphan")


class RefreshResult(str, enum.Enum):
    SUCCESS = "success"   # complete fetch committed, delistings applied
    PARTIAL = "partial"   # fetched products committed, but NO deactivation: fetch incomplete, empty, or shrink guard tripped
    FAILED = "failed"     # nothing from this run was committed (or it was superseded / abandoned)
    SKIPPED = "skipped"   # another refresh of the same store held the claim; this one did nothing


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

    # Refresh-run bookkeeping. The row's own `id` is the run identity:
    # products written by this run get Product.last_seen_run_id = id.
    fetch_complete = Column(Boolean, nullable=True)
    products_deactivated = Column(Integer, nullable=True)
    diagnostics = Column(JSONB, nullable=True)  # FetchResult.diagnostics() + deactivation decision
    # Job that started this run (NULL for direct calls). Lets a re-delivered job
    # take over the store claim left behind by its own earlier, dead attempt.
    job_id = Column(UUID(as_uuid=True), nullable=True)

    store = relationship("Store", back_populates="refreshes")
