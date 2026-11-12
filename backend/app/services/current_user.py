"""
V1 has no login flow — it's a personal tool, one deck per install. This
ensures a single default User row exists and hands back its id, so every
other table (stores, saved_products, alerts) is already shaped correctly
for when real auth/multi-user support is added later — that becomes a
change isolated to this file plus adding a login endpoint, not a schema
migration.
"""
import uuid
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.user import User

DEFAULT_USER_EMAIL = "you@shopdeck.local"


def get_or_create_default_user(db: Session) -> User:
    user = db.execute(select(User).where(User.email == DEFAULT_USER_EMAIL)).scalar_one_or_none()
    if user is not None:
        return user
    # Atomic get-or-create. The frontend fires several requests at once on
    # first load; a SELECT-then-INSERT let two of them insert the default user
    # concurrently and one failed with a unique violation (found by the
    # Playwright end-to-end tests).
    db.execute(
        pg_insert(User)
        .values(id=uuid.uuid4(), email=DEFAULT_USER_EMAIL, role="user")
        .on_conflict_do_nothing(index_elements=["email"])
    )
    db.commit()
    return db.execute(select(User).where(User.email == DEFAULT_USER_EMAIL)).scalar_one()


def get_current_user_id(db: Session) -> UUID:
    return get_or_create_default_user(db).id
