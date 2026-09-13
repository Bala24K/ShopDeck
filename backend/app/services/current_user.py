"""
V1 has no login flow — it's a personal tool, one deck per install. This
ensures a single default User row exists and hands back its id, so every
other table (stores, saved_products, alerts) is already shaped correctly
for when real auth/multi-user support is added later — that becomes a
change isolated to this file plus adding a login endpoint, not a schema
migration.
"""
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.user import User

DEFAULT_USER_EMAIL = "you@shopdeck.local"


def get_or_create_default_user(db: Session) -> User:
    user = db.query(User).filter(User.email == DEFAULT_USER_EMAIL).first()
    if user is None:
        user = User(email=DEFAULT_USER_EMAIL)
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


def get_current_user_id(db: Session) -> UUID:
    return get_or_create_default_user(db).id
