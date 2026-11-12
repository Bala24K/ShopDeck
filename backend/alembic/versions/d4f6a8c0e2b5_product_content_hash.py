"""product content hash and embedding model

Revision ID: d4f6a8c0e2b5
Revises: c9e2f4a7b1d3
Create Date: 2026-11-12

content_hash lets the bulk ingestion path skip products whose normalized
content (incl. variants, tags and embedding model) is unchanged.
embedding_model records which model produced products.embedding.
Both nullable: existing rows are simply rewritten once on their next refresh.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "d4f6a8c0e2b5"
down_revision: Union[str, Sequence[str], None] = "c9e2f4a7b1d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("products", sa.Column("content_hash", sa.String(length=64), nullable=True))
    op.add_column("products", sa.Column("embedding_model", sa.String(length=100), nullable=True))


def downgrade() -> None:
    op.drop_column("products", "embedding_model")
    op.drop_column("products", "content_hash")
