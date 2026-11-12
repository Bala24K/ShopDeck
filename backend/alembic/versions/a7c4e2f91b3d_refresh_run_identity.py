"""refresh run identity, fencing token and refresh diagnostics

Revision ID: a7c4e2f91b3d
Revises: 8fc555def9db
Create Date: 2026-11-12

Adds what crash-safe, completeness-aware store refresh needs:

- products.last_seen_run_id      run marker; deactivation targets rows not seen by a complete run
- stores.current_refresh_id      fencing token for the refresh that holds the store's claim
- store_refreshes.fetch_complete / products_deactivated / diagnostics
- refreshresult enum value SKIPPED  (lost the claim to a concurrent refresh)

All new columns are nullable with no backfill, so this is safe on databases
that already hold stores, products and refresh history: existing products
get last_seen_run_id = NULL, which the next *complete* refresh treats as
"not seen by this run", exactly like the old NOT IN (...) logic did.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "a7c4e2f91b3d"
down_revision: Union[str, Sequence[str], None] = "8fc555def9db"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Enum labels are the Python member *names* (SQLAlchemy stores .name).
    # ADD VALUE inside a transaction is fine on PG >= 12 as long as the new
    # value isn't used in the same transaction, which it isn't here.
    op.execute("ALTER TYPE refreshresult ADD VALUE IF NOT EXISTS 'SKIPPED'")

    op.add_column("products", sa.Column("last_seen_run_id", sa.UUID(), nullable=True))
    op.add_column("stores", sa.Column("current_refresh_id", sa.UUID(), nullable=True))
    op.add_column("store_refreshes", sa.Column("fetch_complete", sa.Boolean(), nullable=True))
    op.add_column("store_refreshes", sa.Column("products_deactivated", sa.Integer(), nullable=True))
    op.add_column("store_refreshes", sa.Column("diagnostics", postgresql.JSONB(astext_type=sa.Text()), nullable=True))



def downgrade() -> None:
    op.drop_column("store_refreshes", "diagnostics")
    op.drop_column("store_refreshes", "products_deactivated")
    op.drop_column("store_refreshes", "fetch_complete")
    op.drop_column("stores", "current_refresh_id")
    op.drop_column("products", "last_seen_run_id")
    # Postgres can't drop an enum value without recreating the type; 'SKIPPED'
    # stays in refreshresult (same approach as the earlier enum migrations).
    # Rows already marked SKIPPED keep that value.
