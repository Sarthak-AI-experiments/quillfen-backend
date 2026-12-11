"""Create (or reset) the first Administrator on a fresh organisation database.

Used when a new org is launched on its own environment (field report, 2026-11-05):
migrations seed the system profiles but no users, so nobody can log in until
this runs. Pass the bcrypt hash, not the password, so the plaintext never has
to travel through SSM command history:

    HASH=$(python -c "from app.auth.password import hash_password; print(hash_password('…'))")
    python -m scripts.bootstrap_admin --email admin@example.com --name "Org Admin" --password-hash "$HASH"

Idempotent: an existing user with that email gets the Administrator profile,
is re-activated and has the password reset.
"""
from __future__ import annotations

import argparse
import sys

from app.database import SessionLocal
from app.models.permission import Profile
from app.models.user import User


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--password-hash", required=True, help="bcrypt hash from app.auth.password.hash_password")
    args = ap.parse_args()

    db = SessionLocal()
    try:
        admin = db.query(Profile).filter(Profile.name == "Administrator").first()
        if admin is None:
            sys.exit("Administrator profile missing — run `alembic upgrade head` first")
        email = args.email.strip().lower()
        user = db.query(User).filter(User.email == email).first()
        if user is None:
            user = User(email=email, name=args.name, password_hash=args.password_hash,
                        profile_id=admin.id, active=True, lifecycle_stage="active")
            db.add(user)
            action = "created"
        else:
            user.name = args.name
            user.password_hash = args.password_hash
            user.profile_id = admin.id
            user.active = True
            user.lifecycle_stage = "active"
            action = "updated"
        db.commit()
        print(f"administrator {action}: {email} (id={user.id})")
    finally:
        db.close()


if __name__ == "__main__":
    main()
