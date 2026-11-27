"""
Discovery data model (migration f2b4d6e8a0c1). Global, not per user:
a retailer listing is the same for everyone who searches for it.

  categories            mirror of the code-defined category schemas
  retailers             configured sources (connector + policy + status)
  canonical_products    product identity across retailers
  listings              one retailer's page for a product (raw data kept)
  listing_variants      size/colour/configuration of a listing
  attribute_observations  every extracted value with provenance
  price_observations    append-only price/availability history (on change)
  reviews, review_evidence  permitted review text and quoted theme evidence
  match_decisions       entity-resolution outcomes, correctable
  query_cache           per-retailer search result cache (fresh/stale windows)
  research_sessions, shortlist_items  per-user research history

Generated columns (search_tsv) exist in the tables but are not mapped.
"""
import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    ARRAY, BigInteger, Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey, Integer, Numeric, String, Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship

from app.database.session import Base


def _uuid():
    return Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


class Category(Base):
    __tablename__ = "categories"

    key = Column(String(120), primary_key=True)
    parent_key = Column(String(120), nullable=True)
    label = Column(String(200), nullable=False)
    version = Column(Integer, nullable=False)
    schema_hash = Column(String(64), nullable=False)
    schema = Column(JSONB, nullable=False)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class Retailer(Base):
    __tablename__ = "retailers"

    id = _uuid()
    key = Column(String(80), nullable=False, unique=True)        # stable slug, e.g. "shopify:example.in"
    name = Column(String(200), nullable=False)
    connector_type = Column(String(40), nullable=False)          # registry key in app.discovery.connectors
    base_url = Column(Text, nullable=False)
    region = Column(String(8), nullable=True)                    # ISO country, e.g. "IN"
    currency = Column(String(8), nullable=True)
    categories = Column(ARRAY(String(120)), nullable=False, default=list)  # category keys it carries ([] = any)
    status = Column(String(30), nullable=False, default="disabled")  # live | awaiting_credentials | disabled | blocked_by_policy
    status_detail = Column(Text, nullable=True)
    policy = Column(JSONB, nullable=False, default=dict)         # rate limit, freshness, page caps
    access_check = Column(JSONB, nullable=True)                  # robots.txt / terms review result
    access_checked_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class CanonicalProduct(Base):
    __tablename__ = "canonical_products"

    id = _uuid()
    category_key = Column(String(120), ForeignKey("categories.key"), nullable=False)
    schema_version = Column(Integer, nullable=False)
    brand = Column(String(200), nullable=True)
    model = Column(String(200), nullable=True)
    mpn = Column(String(120), nullable=True)
    gtin = Column(String(20), nullable=True)
    title = Column(String(500), nullable=False)
    attrs = Column(JSONB, nullable=False, default=dict)          # identity attributes the listings agree on
    embedding = Column(Vector(256), nullable=True)
    embedding_model = Column(String(100), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    listings = relationship("Listing", back_populates="canonical_product")


class Listing(Base):
    __tablename__ = "listings"
    __table_args__ = (UniqueConstraint("retailer_id", "source_product_id", name="uq_listing_retailer_source"),)

    id = _uuid()
    retailer_id = Column(UUID(as_uuid=True), ForeignKey("retailers.id", ondelete="CASCADE"), nullable=False)
    source_product_id = Column(String(255), nullable=False)
    canonical_product_id = Column(UUID(as_uuid=True), ForeignKey("canonical_products.id", ondelete="SET NULL"), nullable=True)
    category_key = Column(String(120), ForeignKey("categories.key"), nullable=True)
    schema_version = Column(Integer, nullable=True)

    title = Column(String(500), nullable=False)
    brand = Column(String(200), nullable=True)
    description = Column(Text, nullable=True)
    url = Column(Text, nullable=False)
    seller = Column(String(200), nullable=True)
    images = Column(ARRAY(Text), nullable=False, default=list)

    currency = Column(String(8), nullable=True)
    price_min = Column(Numeric(12, 2), nullable=True)            # lowest current variant price
    price_max = Column(Numeric(12, 2), nullable=True)
    availability = Column(String(20), nullable=False, default="unknown")

    # Best value per attribute key, from attribute_observations:
    #   {"ram_gb": {"v": 16.0, "u": "GB", "verified": true, "m": "spec_table"}}
    attrs = Column(JSONB, nullable=False, default=dict)
    raw = Column(JSONB, nullable=True)                           # source payload, for traceability
    content_hash = Column(String(64), nullable=True)
    extraction_status = Column(String(20), nullable=False, default="pending")  # pending | basic | detailed | failed
    embedding = Column(Vector(256), nullable=True)
    embedding_model = Column(String(100), nullable=True)

    first_seen_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_fetched_at = Column(DateTime, nullable=False, default=datetime.utcnow)   # content last retrieved
    last_checked_at = Column(DateTime, nullable=True)                             # price/stock last revalidated
    gone_at = Column(DateTime, nullable=True)                                     # source says removed; history kept

    retailer = relationship("Retailer")
    canonical_product = relationship("CanonicalProduct", back_populates="listings")
    variants = relationship("ListingVariant", back_populates="listing", cascade="all, delete-orphan")


class ListingVariant(Base):
    __tablename__ = "listing_variants"
    __table_args__ = (UniqueConstraint("listing_id", "source_variant_id", name="uq_variant_listing_source"),)

    id = _uuid()
    listing_id = Column(UUID(as_uuid=True), ForeignKey("listings.id", ondelete="CASCADE"), nullable=False)
    source_variant_id = Column(String(255), nullable=False)
    title = Column(String(300), nullable=True)
    axes = Column(JSONB, nullable=False, default=dict)           # {"size": "M", "colour": "black"} (canonical values)
    gtin = Column(String(20), nullable=True)
    sku = Column(String(120), nullable=True)
    price = Column(Numeric(12, 2), nullable=True)
    currency = Column(String(8), nullable=True)
    availability = Column(String(20), nullable=False, default="unknown")
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    listing = relationship("Listing", back_populates="variants")


class AttributeObservation(Base):
    __tablename__ = "attribute_observations"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    listing_id = Column(UUID(as_uuid=True), ForeignKey("listings.id", ondelete="CASCADE"), nullable=False)
    variant_id = Column(UUID(as_uuid=True), ForeignKey("listing_variants.id", ondelete="CASCADE"), nullable=True)
    attribute_key = Column(String(80), nullable=False)
    raw_value = Column(Text, nullable=True)                      # exactly what the source said
    value = Column(JSONB, nullable=False)                        # normalised value
    unit = Column(String(16), nullable=True)
    source = Column(String(40), nullable=False)                  # feed | variant_options | spec_table | title | description | user
    method = Column(String(20), nullable=False)                  # Method name, lower-case
    confidence = Column(Float, nullable=False)
    verified = Column(Boolean, nullable=False)
    extractor = Column(String(60), nullable=False)               # extractor id + version
    schema_version = Column(Integer, nullable=False)
    observed_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class PriceObservation(Base):
    __tablename__ = "price_observations"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    listing_id = Column(UUID(as_uuid=True), ForeignKey("listings.id", ondelete="CASCADE"), nullable=False)
    variant_id = Column(UUID(as_uuid=True), ForeignKey("listing_variants.id", ondelete="CASCADE"), nullable=True)
    observed_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    price = Column(Numeric(12, 2), nullable=True)
    currency = Column(String(8), nullable=True)
    availability = Column(String(20), nullable=False)
    source = Column(String(30), nullable=False)                  # search | detail | revalidate


class Review(Base):
    __tablename__ = "reviews"
    __table_args__ = (UniqueConstraint("listing_id", "source_review_id", name="uq_review_listing_source"),)

    id = _uuid()
    listing_id = Column(UUID(as_uuid=True), ForeignKey("listings.id", ondelete="CASCADE"), nullable=False)
    source_review_id = Column(String(255), nullable=False)
    rating = Column(Float, nullable=True)                        # normalised to 0–5
    title = Column(String(500), nullable=True)
    body = Column(Text, nullable=False)
    author_hash = Column(String(64), nullable=True)              # sha256 of the author handle; no raw names stored
    verified_purchase = Column(Boolean, nullable=True)           # None = source doesn't say
    reviewed_at = Column(DateTime, nullable=True)
    url = Column(Text, nullable=True)
    text_hash = Column(String(64), nullable=False)               # duplicate detection
    flags = Column(ARRAY(String(40)), nullable=False, default=list)  # duplicate_text | burst | cross_product_duplicate
    fetched_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class ReviewEvidence(Base):
    __tablename__ = "review_evidence"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    review_id = Column(UUID(as_uuid=True), ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False)
    listing_id = Column(UUID(as_uuid=True), ForeignKey("listings.id", ondelete="CASCADE"), nullable=False)
    theme_key = Column(String(60), nullable=False)
    polarity = Column(String(10), nullable=False)                # positive | negative
    quote = Column(Text, nullable=False)                         # must be an exact substring of the review
    quote_start = Column(Integer, nullable=False)
    quote_end = Column(Integer, nullable=False)
    method = Column(String(20), nullable=False)                  # lexicon | llm
    confidence = Column(Float, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class MatchDecision(Base):
    __tablename__ = "match_decisions"
    __table_args__ = (
        UniqueConstraint("left_listing_id", "right_listing_id", name="uq_match_pair"),
        CheckConstraint("left_listing_id < right_listing_id", name="ck_match_pair_ordered"),
    )

    id = _uuid()
    left_listing_id = Column(UUID(as_uuid=True), ForeignKey("listings.id", ondelete="CASCADE"), nullable=False)
    right_listing_id = Column(UUID(as_uuid=True), ForeignKey("listings.id", ondelete="CASCADE"), nullable=False)
    outcome = Column(String(20), nullable=False)                 # same_product | variant | similar | unrelated
    status = Column(String(20), nullable=False)                  # proposed | accepted | rejected | corrected
    confidence = Column(Float, nullable=False)
    signals = Column(JSONB, nullable=False, default=dict)
    decided_by = Column(String(80), nullable=False)              # "system:<version>" or "user:<uuid>"
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class QueryCache(Base):
    __tablename__ = "query_cache"
    __table_args__ = (UniqueConstraint("retailer_id", "query_hash", "page", name="uq_query_cache_key"),)

    id = _uuid()
    retailer_id = Column(UUID(as_uuid=True), ForeignKey("retailers.id", ondelete="CASCADE"), nullable=False)
    query_hash = Column(String(64), nullable=False)
    page = Column(Integer, nullable=False)
    query = Column(JSONB, nullable=False)                        # the retailer query actually sent
    status = Column(String(20), nullable=False)                  # ok | empty | error
    listing_ids = Column(ARRAY(UUID(as_uuid=True)), nullable=False, default=list)
    has_more = Column(Boolean, nullable=False, default=False)
    next_cursor = Column(JSONB, nullable=True)
    error = Column(JSONB, nullable=True)
    fetched_at = Column(DateTime, nullable=False)
    fresh_until = Column(DateTime, nullable=False)
    stale_until = Column(DateTime, nullable=False)


class ResearchSession(Base):
    __tablename__ = "research_sessions"

    id = _uuid()
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    original_query = Column(Text, nullable=False)
    category_key = Column(String(120), nullable=True)
    structured = Column(JSONB, nullable=False)                   # current StructuredQuery
    versions = Column(JSONB, nullable=False, default=list)       # prior StructuredQuery edits, oldest first
    status = Column(String(20), nullable=False, default="open")  # open | running | done | failed
    summary = Column(JSONB, nullable=True)                       # per-retailer outcome of the last run
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class ShortlistItem(Base):
    __tablename__ = "shortlist_items"
    __table_args__ = (
        UniqueConstraint("user_id", "listing_id", name="uq_shortlist_user_listing"),
        CheckConstraint("listing_id IS NOT NULL OR canonical_product_id IS NOT NULL", name="ck_shortlist_target"),
    )

    id = _uuid()
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    session_id = Column(UUID(as_uuid=True), ForeignKey("research_sessions.id", ondelete="SET NULL"), nullable=True)
    listing_id = Column(UUID(as_uuid=True), ForeignKey("listings.id", ondelete="CASCADE"), nullable=True)
    canonical_product_id = Column(UUID(as_uuid=True), ForeignKey("canonical_products.id", ondelete="CASCADE"), nullable=True)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
