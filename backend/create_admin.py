"""Interactive CLI to create a RESQ360 administrator account securely."""

from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import or_

from backend.app import create_app
from backend.extensions import db
from backend.models import Account


def main() -> int:
    root_dir = Path(__file__).resolve().parent.parent
    load_dotenv(root_dir / ".env")
    db_uri = (
        os.environ.get("RESQ360_DATABASE_URI")
        or os.environ.get("SQLALCHEMY_DATABASE_URI")
        or os.environ.get("DATABASE_URL")
    )
    app = create_app({"SQLALCHEMY_DATABASE_URI": db_uri} if db_uri else None)

    print("=== Create RESQ360 Administrator ===")
    name = (os.environ.get("ADMIN_NAME") or "").strip() or input("Full Name: ").strip()
    identifier = (os.environ.get("ADMIN_USERNAME") or "").strip().lower() or input("Email / Username: ").strip().lower()
    phone = (os.environ.get("ADMIN_PHONE") or "").strip() or input("Phone: ").strip()

    if not name or not identifier or not phone:
        print("Error: Name, email/username, and phone are all required.", file=sys.stderr)
        return 1

    env_pw = os.environ.get("ADMIN_PASSWORD")
    if env_pw is not None and env_pw != "":
        pw1 = env_pw
        pw2 = env_pw
    else:
        pw1 = getpass.getpass("Password (min 8 chars, hidden): ")
        if len(pw1) < 8:
            print("Error: Password must be at least 8 characters.", file=sys.stderr)
            return 1
        pw2 = getpass.getpass("Confirm Password (hidden): ")

    if len(pw1) < 8:
        print("Error: Password must be at least 8 characters.", file=sys.stderr)
        return 1
    if pw1 != pw2:
        print("Error: Passwords do not match.", file=sys.stderr)
        return 1

    with app.app_context():
        existing = Account.query.filter(
            or_(Account.username == identifier, Account.email == identifier)
        ).first()
        if existing:
            print(f"Error: An account with username/email '{identifier}' already exists.", file=sys.stderr)
            return 1

        acc = Account(
            username=identifier,
            email=identifier,
            phone=phone,
            name=name,
            role="admin",
        )
        acc.set_password(pw1)
        db.session.add(acc)
        db.session.commit()
        print(f"Created admin account #{acc.id} ({acc.username}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
