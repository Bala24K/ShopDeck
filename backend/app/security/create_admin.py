"""
Create (or promote) an admin account from the command line — the only way to
obtain the admin role, since self-registration can't assign it.

    python -m app.security.create_admin admin@example.com
    (prompts for the password; or set SHOPDECK_ADMIN_PASSWORD)
"""
from __future__ import annotations

import argparse
import getpass
import os

from app.database.session import SessionLocal
from app.models.user import User
from app.security.auth import hash_password


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Create or promote a ShopDeck admin user")
    parser.add_argument("email")
    args = parser.parse_args(argv)
    password = os.environ.get("SHOPDECK_ADMIN_PASSWORD") or getpass.getpass("Password: ")
    if len(password) < 12:
        raise SystemExit("Admin passwords must be at least 12 characters")
    with SessionLocal() as session:
        user = session.query(User).filter(User.email == args.email).first()
        if user is None:
            user = User(email=args.email)
            session.add(user)
        user.hashed_password = hash_password(password)
        user.role = "admin"
        session.commit()
        print(f"{args.email} is now an admin")


if __name__ == "__main__":
    main()
