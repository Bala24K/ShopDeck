"""
Grant a role to an existing account. Self-registration always creates
"user"; this is how someone becomes a "researcher" (or goes back to "user").
Admins are created with `python -m app.security.create_admin`.

    python -m app.security.set_role someone@example.com researcher

Writes to whatever DATABASE_URL points at.
"""
from __future__ import annotations

import argparse

from app.database.session import SessionLocal
from app.models.user import User

GRANTABLE = ("user", "researcher")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Set a ShopDeck user's role")
    parser.add_argument("email")
    parser.add_argument("role", choices=GRANTABLE, help="use app.security.create_admin for admin")
    args = parser.parse_args(argv)
    with SessionLocal() as session:
        user = session.query(User).filter(User.email == args.email).first()
        if user is None:
            raise SystemExit(f"No account for {args.email}; they need to register first")
        if user.role == "admin":
            raise SystemExit(f"{args.email} is an admin; demote admins deliberately in the database, not with this command")
        user.role = args.role
        session.commit()
    print(f"{args.email} is now a {args.role}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
