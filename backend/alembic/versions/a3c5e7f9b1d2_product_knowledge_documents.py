"""product knowledge documents: link documents to the catalogue products and
discovery listings they were generated from

Revision ID: a3c5e7f9b1d2
Revises: f2b4d6e8a0c1
Create Date: 2026-11-27

Catalogue products (the deck) and discovery listings (research) are turned
into RAG documents by app/knowledge. This migration gives `documents` what
that needs:

  * source_kind: upload | catalogue_product | discovery_listing
  * product_id / listing_id: the source row, ON DELETE CASCADE, so removing
    a store or a listing removes its documents and chunks with it
  * content_hash: generated content + builder version + embedding model;
    an unchanged product is never re-chunked or re-embedded
  * user_id becomes nullable: listing documents are shared (listings are
    global, like the discovery tables), so they have no owner. A CHECK keeps
    every other document owned.

The unique partial indexes double as the lookup index for sync and make a
concurrent duplicate insert impossible.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "a3c5e7f9b1d2"
down_revision: Union[str, None] = "f2b4d6e8a0c1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("source_kind", sa.String(30), nullable=False, server_default="upload"))
    op.add_column("documents", sa.Column("product_id", UUID(as_uuid=True), nullable=True))
    op.add_column("documents", sa.Column("listing_id", UUID(as_uuid=True), nullable=True))
    op.add_column("documents", sa.Column("content_hash", sa.String(64), nullable=True))
    op.create_foreign_key("fk_documents_product_id", "documents", "products", ["product_id"], ["id"], ondelete="CASCADE")
    op.create_foreign_key("fk_documents_listing_id", "documents", "listings", ["listing_id"], ["id"], ondelete="CASCADE")
    op.create_index("uq_documents_product_id", "documents", ["product_id"], unique=True,
                    postgresql_where=sa.text("product_id IS NOT NULL"))
    op.create_index("uq_documents_listing_id", "documents", ["listing_id"], unique=True,
                    postgresql_where=sa.text("listing_id IS NOT NULL"))
    op.create_index("ix_documents_source_kind", "documents", ["source_kind"])
    op.alter_column("documents", "user_id", existing_type=UUID(as_uuid=True), nullable=True)
    op.create_check_constraint(
        "ck_documents_owner_or_shared_listing", "documents",
        "user_id IS NOT NULL OR (source_kind = 'discovery_listing' AND listing_id IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_documents_source_kind", "documents",
        "source_kind IN ('upload', 'catalogue_product', 'discovery_listing')",
    )


def downgrade() -> None:
    # Generated documents are derived data: drop them (chunks cascade) so
    # user_id can be NOT NULL again. Uploaded documents are untouched.
    op.execute("DELETE FROM documents WHERE source_kind <> 'upload'")
    op.drop_constraint("ck_documents_source_kind", "documents", type_="check")
    op.drop_constraint("ck_documents_owner_or_shared_listing", "documents", type_="check")
    op.alter_column("documents", "user_id", existing_type=UUID(as_uuid=True), nullable=False)
    op.drop_index("ix_documents_source_kind", table_name="documents")
    op.drop_index("uq_documents_listing_id", table_name="documents")
    op.drop_index("uq_documents_product_id", table_name="documents")
    op.drop_constraint("fk_documents_listing_id", "documents", type_="foreignkey")
    op.drop_constraint("fk_documents_product_id", "documents", type_="foreignkey")
    op.drop_column("documents", "content_hash")
    op.drop_column("documents", "listing_id")
    op.drop_column("documents", "product_id")
    op.drop_column("documents", "source_kind")
