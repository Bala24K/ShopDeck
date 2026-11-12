"""search indexes, product vectors, foreign-key indexes

Revision ID: e7a9c1d3f5b6
Revises: d4f6a8c0e2b5
Create Date: 2026-11-12

* Full text: generated tsvector columns (products, document_chunks,
  documents.title) with GIN indexes, so queries stop computing to_tsvector()
  per row and can use an index.
* Substring fallback: pg_trgm GIN indexes for the ILIKE '%q%' predicates.
* Vectors: products.embedding becomes vector(256) (was float8[]: re-ranked in
  Python, never searchable), HNSW cosine indexes on both vector columns,
  plus document_chunks.embedding_model to track which model produced a vector.
* Foreign keys that had no supporting index.
* Keyset pagination support for the catalogue table.

Whether the planner actually uses these indexes is checked with
EXPLAIN ANALYZE in bench/, not assumed. Index builds lock writes on the
table; on a large production table they would be created CONCURRENTLY
outside a transaction instead.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "e7a9c1d3f5b6"
down_revision: Union[str, Sequence[str], None] = "d4f6a8c0e2b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PRODUCT_TSV = "to_tsvector('english', coalesce(name, '') || ' ' || coalesce(brand, '') || ' ' || coalesce(description, ''))"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    # Leave free space on product pages so a refresh that only touches
    # non-indexed columns (last_seen, last_seen_run_id; is_active unchanged)
    # can do HOT updates and skip index maintenance — otherwise every touched
    # row also gets new GIN / HNSW / B-tree entries. Applies to newly written
    # pages; existing tables reach it as rows are rewritten (or VACUUM FULL).
    op.execute("ALTER TABLE products SET (fillfactor = 70)")

    # ---- products
    op.execute(
        "ALTER TABLE products ALTER COLUMN embedding TYPE vector(256) "
        "USING CASE WHEN embedding IS NULL OR array_length(embedding, 1) <> 256 THEN NULL ELSE embedding::vector(256) END"
    )
    op.execute(f"ALTER TABLE products ADD COLUMN search_tsv tsvector GENERATED ALWAYS AS ({PRODUCT_TSV}) STORED")
    op.execute("CREATE INDEX ix_products_search_tsv ON products USING gin (search_tsv)")
    op.execute("CREATE INDEX ix_products_name_trgm ON products USING gin (name gin_trgm_ops)")
    op.execute("CREATE INDEX ix_products_embedding_hnsw ON products USING hnsw (embedding vector_cosine_ops)")
    # Catalogue keyset pagination (app/api/products.catalogue_statements). The
    # catalogue spans all of a user's stores, so (store_id, col) indexes can't
    # deliver rows in order; these can, and the LIMIT stops the scan early.
    # Measured at 100k rows in bench/README.md (seq scan + sort before).
    op.execute("CREATE INDEX ix_products_active_name_id ON products (name, id) WHERE is_active")
    op.execute("CREATE INDEX ix_products_active_updated_id ON products (last_updated, id) WHERE is_active")
    op.execute("CREATE INDEX ix_products_active_price_id ON products (price, id) WHERE is_active")
    op.execute("CREATE INDEX ix_products_active_price_desc_id ON products (price DESC NULLS LAST, id DESC) WHERE is_active")

    # ---- documents / chunks
    op.add_column("document_chunks", sa.Column("embedding_model", sa.String(length=100), nullable=True))
    op.execute("ALTER TABLE document_chunks ADD COLUMN search_tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', coalesce(content, ''))) STORED")
    op.execute("ALTER TABLE documents ADD COLUMN title_tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', coalesce(title, ''))) STORED")
    op.execute("CREATE INDEX ix_document_chunks_search_tsv ON document_chunks USING gin (search_tsv)")
    op.execute("CREATE INDEX ix_document_chunks_content_trgm ON document_chunks USING gin (content gin_trgm_ops)")
    op.execute("CREATE INDEX ix_documents_title_tsv ON documents USING gin (title_tsv)")
    op.execute("CREATE INDEX ix_document_chunks_embedding_hnsw ON document_chunks USING hnsw (embedding vector_cosine_ops)")
    op.create_index("ix_documents_user_id", "documents", ["user_id"])
    op.create_index("ix_documents_status", "documents", ["status"])

    # ---- foreign keys without a supporting index
    op.create_index("ix_product_variants_product_id", "product_variants", ["product_id"])
    op.create_index("ix_product_tags_tag_id", "product_tags", ["tag_id"])  # PK (product_id, tag_id) covers product_id
    op.create_index("ix_saved_products_product_id", "saved_products", ["product_id"])
    op.create_index("ix_alerts_product_id", "alerts", ["product_id"])
    op.create_index("ix_alerts_user_id", "alerts", ["user_id"])
    op.create_index("ix_store_refreshes_store_started", "store_refreshes", ["store_id", "started_at"])
    op.create_index("ix_stores_user_id", "stores", ["user_id"])


def downgrade() -> None:
    for name, table in [
        ("ix_stores_user_id", "stores"), ("ix_store_refreshes_store_started", "store_refreshes"),
        ("ix_alerts_user_id", "alerts"), ("ix_alerts_product_id", "alerts"),
        ("ix_saved_products_product_id", "saved_products"), ("ix_product_tags_tag_id", "product_tags"),
        ("ix_product_variants_product_id", "product_variants"), ("ix_documents_status", "documents"),
        ("ix_documents_user_id", "documents"),
    ]:
        op.drop_index(name, table_name=table)
    for name in ("ix_products_active_name_id", "ix_products_active_updated_id", "ix_products_active_price_id",
                 "ix_products_active_price_desc_id", "ix_document_chunks_embedding_hnsw", "ix_documents_title_tsv", "ix_document_chunks_content_trgm",
                 "ix_document_chunks_search_tsv", "ix_products_embedding_hnsw", "ix_products_name_trgm", "ix_products_search_tsv"):
        op.execute(f"DROP INDEX IF EXISTS {name}")
    op.execute("ALTER TABLE documents DROP COLUMN title_tsv")
    op.execute("ALTER TABLE document_chunks DROP COLUMN search_tsv")
    op.drop_column("document_chunks", "embedding_model")
    op.execute("ALTER TABLE products RESET (fillfactor)")
    op.execute("ALTER TABLE products DROP COLUMN search_tsv")
    op.execute("ALTER TABLE products ALTER COLUMN embedding TYPE double precision[] USING embedding::real[]::double precision[]")
