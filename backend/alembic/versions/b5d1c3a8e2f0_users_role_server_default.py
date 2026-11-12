"""users.role server default

Revision ID: b5d1c3a8e2f0
Revises: a7c4e2f91b3d
Create Date: 2026-11-12

8fc555def9db (shared history, left untouched) added users.role as NOT NULL
without a server default, so raw inserts that omit the column fail and any
future NOT NULL backfill has nothing to fall back on. This forward
migration sets the default every database should have.

Known limitation it cannot fix: a database created *before* 8fc555def9db
that already contains user rows fails inside 8fc555def9db itself (ADD
COLUMN ... NOT NULL on a non-empty table). A later migration can't repair an
earlier one that doesn't run; see "Upgrading a pre-v2 database" in the
README for the tested workaround.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "b5d1c3a8e2f0"
down_revision: Union[str, Sequence[str], None] = "a7c4e2f91b3d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column("users", "role", server_default="user", existing_type=sa.String(length=50), existing_nullable=False)


def downgrade() -> None:
    op.alter_column("users", "role", server_default=None, existing_type=sa.String(length=50), existing_nullable=False)
