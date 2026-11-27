"""discovery model: categories, retailers, canonical products, listings,
variants, attribute/price observations, reviews, matches, query cache,
research sessions, shortlists

Revision ID: f2b4d6e8a0c1
Revises: e7a9c1d3f5b6
Create Date: 2026-11-12

All new tables; nothing existing is altered, so the deck keeps working
unchanged and the downgrade is a clean drop.

Index choices (verified with EXPLAIN in bench/ before claiming they're used):
  * listings.search_tsv GIN + title trigram GIN + embedding HNSW: the same
    hybrid retrieval pattern as products (app/search/hybrid.py)
  * listings.attrs GIN (jsonb_path_ops): category attribute filters use
    containment (attrs @> '{"gpu_model": {"v": "rtx_4060"}}')
  * (category_key, price_min) WHERE gone_at IS NULL: category + budget is
    the most common restriction
  * price_observations (listing_id, variant_id, observed_at DESC): "latest
    observation" lookups and history charts
  * query_cache unique key doubles as the lookup index
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID

revision: str = "f2b4d6e8a0c1"
down_revision: Union[str, Sequence[str], None] = "e7a9c1d3f5b6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NOW = sa.text("timezone('utc', now())")
LISTING_TSV = "to_tsvector('english', coalesce(title, '') || ' ' || coalesce(brand, '') || ' ' || coalesce(description, ''))"
CANONICAL_TSV = "to_tsvector('english', coalesce(title, '') || ' ' || coalesce(brand, '') || ' ' || coalesce(model, ''))"


def upgrade() -> None:
    op.create_table(
        "categories",
        sa.Column("key", sa.String(120), primary_key=True),
        sa.Column("parent_key", sa.String(120), nullable=True),
        sa.Column("label", sa.String(200), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("schema_hash", sa.String(64), nullable=False),
        sa.Column("schema", JSONB, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=NOW),
    )

    op.create_table(
        "retailers",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("key", sa.String(80), nullable=False, unique=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("connector_type", sa.String(40), nullable=False),
        sa.Column("base_url", sa.Text, nullable=False),
        sa.Column("region", sa.String(8)),
        sa.Column("currency", sa.String(8)),
        sa.Column("categories", ARRAY(sa.String(120)), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(30), nullable=False, server_default="disabled"),
        sa.Column("status_detail", sa.Text),
        sa.Column("policy", JSONB, nullable=False, server_default="{}"),
        sa.Column("access_check", JSONB),
        sa.Column("access_checked_at", sa.DateTime),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=NOW),
    )

    op.create_table(
        "canonical_products",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("category_key", sa.String(120), sa.ForeignKey("categories.key"), nullable=False),
        sa.Column("schema_version", sa.Integer, nullable=False),
        sa.Column("brand", sa.String(200)),
        sa.Column("model", sa.String(200)),
        sa.Column("mpn", sa.String(120)),
        sa.Column("gtin", sa.String(20)),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("attrs", JSONB, nullable=False, server_default="{}"),
        sa.Column("embedding", Vector(256)),
        sa.Column("embedding_model", sa.String(100)),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=NOW),
    )
    op.execute(f"ALTER TABLE canonical_products ADD COLUMN search_tsv tsvector GENERATED ALWAYS AS ({CANONICAL_TSV}) STORED")
    op.create_index("ix_canonical_category", "canonical_products", ["category_key"])
    op.create_index("ix_canonical_gtin", "canonical_products", ["gtin"], postgresql_where=sa.text("gtin IS NOT NULL"))
    op.execute("CREATE INDEX ix_canonical_brand_mpn ON canonical_products (lower(brand), lower(mpn)) WHERE mpn IS NOT NULL")
    op.execute("CREATE INDEX ix_canonical_search_tsv ON canonical_products USING gin (search_tsv)")

    op.create_table(
        "listings",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("retailer_id", UUID(as_uuid=True), sa.ForeignKey("retailers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_product_id", sa.String(255), nullable=False),
        sa.Column("canonical_product_id", UUID(as_uuid=True), sa.ForeignKey("canonical_products.id", ondelete="SET NULL")),
        sa.Column("category_key", sa.String(120), sa.ForeignKey("categories.key")),
        sa.Column("schema_version", sa.Integer),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("brand", sa.String(200)),
        sa.Column("description", sa.Text),
        sa.Column("url", sa.Text, nullable=False),
        sa.Column("seller", sa.String(200)),
        sa.Column("images", ARRAY(sa.Text), nullable=False, server_default="{}"),
        sa.Column("currency", sa.String(8)),
        sa.Column("price_min", sa.Numeric(12, 2)),
        sa.Column("price_max", sa.Numeric(12, 2)),
        sa.Column("availability", sa.String(20), nullable=False, server_default="unknown"),
        sa.Column("attrs", JSONB, nullable=False, server_default="{}"),
        sa.Column("raw", JSONB),
        sa.Column("content_hash", sa.String(64)),
        sa.Column("extraction_status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("embedding", Vector(256)),
        sa.Column("embedding_model", sa.String(100)),
        sa.Column("first_seen_at", sa.DateTime, nullable=False, server_default=NOW),
        sa.Column("last_fetched_at", sa.DateTime, nullable=False, server_default=NOW),
        sa.Column("last_checked_at", sa.DateTime),
        sa.Column("gone_at", sa.DateTime),
        sa.UniqueConstraint("retailer_id", "source_product_id", name="uq_listing_retailer_source"),
    )
    op.execute(f"ALTER TABLE listings ADD COLUMN search_tsv tsvector GENERATED ALWAYS AS ({LISTING_TSV}) STORED")
    op.execute("CREATE INDEX ix_listings_search_tsv ON listings USING gin (search_tsv)")
    op.execute("CREATE INDEX ix_listings_title_trgm ON listings USING gin (title gin_trgm_ops)")
    op.execute("CREATE INDEX ix_listings_embedding_hnsw ON listings USING hnsw (embedding vector_cosine_ops)")
    op.execute("CREATE INDEX ix_listings_attrs ON listings USING gin (attrs jsonb_path_ops)")
    op.execute("CREATE INDEX ix_listings_category_price ON listings (category_key, price_min) WHERE gone_at IS NULL")
    op.create_index("ix_listings_canonical", "listings", ["canonical_product_id"])
    # exact-GTIN candidate lookup for product matching (app/discovery/matching.py)
    op.execute("CREATE INDEX ix_listings_gtin ON listings ((raw -> 'identifiers' ->> 'gtin')) "
               "WHERE (raw -> 'identifiers' ->> 'gtin') IS NOT NULL")
    op.create_index("ix_listings_last_checked", "listings", ["last_checked_at"])

    op.create_table(
        "listing_variants",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("listing_id", UUID(as_uuid=True), sa.ForeignKey("listings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_variant_id", sa.String(255), nullable=False),
        sa.Column("title", sa.String(300)),
        sa.Column("axes", JSONB, nullable=False, server_default="{}"),
        sa.Column("gtin", sa.String(20)),
        sa.Column("sku", sa.String(120)),
        sa.Column("price", sa.Numeric(12, 2)),
        sa.Column("currency", sa.String(8)),
        sa.Column("availability", sa.String(20), nullable=False, server_default="unknown"),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=NOW),
        sa.UniqueConstraint("listing_id", "source_variant_id", name="uq_variant_listing_source"),
    )
    op.create_index("ix_listing_variants_gtin", "listing_variants", ["gtin"], postgresql_where=sa.text("gtin IS NOT NULL"))

    op.create_table(
        "attribute_observations",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("listing_id", UUID(as_uuid=True), sa.ForeignKey("listings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("variant_id", UUID(as_uuid=True), sa.ForeignKey("listing_variants.id", ondelete="CASCADE")),
        sa.Column("attribute_key", sa.String(80), nullable=False),
        sa.Column("raw_value", sa.Text),
        sa.Column("value", JSONB, nullable=False),
        sa.Column("unit", sa.String(16)),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("method", sa.String(20), nullable=False),
        sa.Column("confidence", sa.Float, nullable=False),
        sa.Column("verified", sa.Boolean, nullable=False),
        sa.Column("extractor", sa.String(60), nullable=False),
        sa.Column("schema_version", sa.Integer, nullable=False),
        sa.Column("observed_at", sa.DateTime, nullable=False, server_default=NOW),
    )
    op.create_index("ix_attr_obs_listing_key", "attribute_observations", ["listing_id", "attribute_key"])
    op.create_index("ix_attr_obs_variant", "attribute_observations", ["variant_id"])

    op.create_table(
        "price_observations",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("listing_id", UUID(as_uuid=True), sa.ForeignKey("listings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("variant_id", UUID(as_uuid=True), sa.ForeignKey("listing_variants.id", ondelete="CASCADE")),
        sa.Column("observed_at", sa.DateTime, nullable=False, server_default=NOW),
        sa.Column("price", sa.Numeric(12, 2)),
        sa.Column("currency", sa.String(8)),
        sa.Column("availability", sa.String(20), nullable=False),
        sa.Column("source", sa.String(30), nullable=False),
    )
    op.execute("CREATE INDEX ix_price_obs_latest ON price_observations (listing_id, variant_id, observed_at DESC)")
    op.create_index("ix_price_obs_variant", "price_observations", ["variant_id"])

    op.create_table(
        "reviews",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("listing_id", UUID(as_uuid=True), sa.ForeignKey("listings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_review_id", sa.String(255), nullable=False),
        sa.Column("rating", sa.Float),
        sa.Column("title", sa.String(500)),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("author_hash", sa.String(64)),
        sa.Column("verified_purchase", sa.Boolean),
        sa.Column("reviewed_at", sa.DateTime),
        sa.Column("url", sa.Text),
        sa.Column("text_hash", sa.String(64), nullable=False),
        sa.Column("flags", ARRAY(sa.String(40)), nullable=False, server_default="{}"),
        sa.Column("fetched_at", sa.DateTime, nullable=False, server_default=NOW),
        sa.UniqueConstraint("listing_id", "source_review_id", name="uq_review_listing_source"),
    )
    op.create_index("ix_reviews_text_hash", "reviews", ["text_hash"])

    op.create_table(
        "review_evidence",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("review_id", UUID(as_uuid=True), sa.ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("listing_id", UUID(as_uuid=True), sa.ForeignKey("listings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("theme_key", sa.String(60), nullable=False),
        sa.Column("polarity", sa.String(10), nullable=False),
        sa.Column("quote", sa.Text, nullable=False),
        sa.Column("quote_start", sa.Integer, nullable=False),
        sa.Column("quote_end", sa.Integer, nullable=False),
        sa.Column("method", sa.String(20), nullable=False),
        sa.Column("confidence", sa.Float, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=NOW),
        sa.CheckConstraint("polarity IN ('positive', 'negative')", name="ck_review_evidence_polarity"),
    )
    op.create_index("ix_review_evidence_listing_theme", "review_evidence", ["listing_id", "theme_key"])
    op.create_index("ix_review_evidence_review", "review_evidence", ["review_id"])

    op.create_table(
        "match_decisions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("left_listing_id", UUID(as_uuid=True), sa.ForeignKey("listings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("right_listing_id", UUID(as_uuid=True), sa.ForeignKey("listings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("confidence", sa.Float, nullable=False),
        sa.Column("signals", JSONB, nullable=False, server_default="{}"),
        sa.Column("decided_by", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=NOW),
        sa.UniqueConstraint("left_listing_id", "right_listing_id", name="uq_match_pair"),
        sa.CheckConstraint("left_listing_id < right_listing_id", name="ck_match_pair_ordered"),
        sa.CheckConstraint("outcome IN ('same_product', 'variant', 'similar', 'unrelated')", name="ck_match_outcome"),
        sa.CheckConstraint("status IN ('proposed', 'accepted', 'rejected', 'corrected')", name="ck_match_status"),
    )
    op.create_index("ix_match_right", "match_decisions", ["right_listing_id"])

    op.create_table(
        "query_cache",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("retailer_id", UUID(as_uuid=True), sa.ForeignKey("retailers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("query_hash", sa.String(64), nullable=False),
        sa.Column("page", sa.Integer, nullable=False),
        sa.Column("query", JSONB, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("listing_ids", ARRAY(UUID(as_uuid=True)), nullable=False, server_default="{}"),
        sa.Column("has_more", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("next_cursor", JSONB),
        sa.Column("error", JSONB),
        sa.Column("fetched_at", sa.DateTime, nullable=False),
        sa.Column("fresh_until", sa.DateTime, nullable=False),
        sa.Column("stale_until", sa.DateTime, nullable=False),
        sa.UniqueConstraint("retailer_id", "query_hash", "page", name="uq_query_cache_key"),
    )
    op.create_index("ix_query_cache_stale_until", "query_cache", ["stale_until"])

    op.create_table(
        "research_sessions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("original_query", sa.Text, nullable=False),
        sa.Column("category_key", sa.String(120)),
        sa.Column("structured", JSONB, nullable=False),
        sa.Column("versions", JSONB, nullable=False, server_default="[]"),
        sa.Column("status", sa.String(20), nullable=False, server_default="open"),
        sa.Column("summary", JSONB),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=NOW),
    )
    op.execute("CREATE INDEX ix_research_sessions_user_updated ON research_sessions (user_id, updated_at DESC)")

    op.create_table(
        "shortlist_items",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("session_id", UUID(as_uuid=True), sa.ForeignKey("research_sessions.id", ondelete="SET NULL")),
        sa.Column("listing_id", UUID(as_uuid=True), sa.ForeignKey("listings.id", ondelete="CASCADE")),
        sa.Column("canonical_product_id", UUID(as_uuid=True), sa.ForeignKey("canonical_products.id", ondelete="CASCADE")),
        sa.Column("note", sa.Text),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=NOW),
        sa.UniqueConstraint("user_id", "listing_id", name="uq_shortlist_user_listing"),
        sa.CheckConstraint("listing_id IS NOT NULL OR canonical_product_id IS NOT NULL", name="ck_shortlist_target"),
    )
    op.create_index("ix_shortlist_session", "shortlist_items", ["session_id"])
    op.create_index("ix_shortlist_listing", "shortlist_items", ["listing_id"])
    op.create_index("ix_shortlist_canonical", "shortlist_items", ["canonical_product_id"])


def downgrade() -> None:
    for table in ("shortlist_items", "research_sessions", "query_cache", "match_decisions", "review_evidence", "reviews",
                  "price_observations", "attribute_observations", "listing_variants", "listings", "canonical_products",
                  "retailers", "categories"):
        op.drop_table(table)
