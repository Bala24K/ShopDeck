"""users.role server default

Revision ID: b5d1c3a8e2f0
Revises: a7c4e2f91b3d
Create Date: 2026-11-12

8fc555def9db originally added users.role as NOT NULL without a server
default. This forward migration sets the default for databases that ran
that original version. 8fc555def9db itself now adds the column with the
same default, so a database created before it that already has users
upgrades directly; both paths end with the same schema.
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
