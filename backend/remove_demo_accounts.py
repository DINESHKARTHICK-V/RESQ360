"""Safely remove known seeded demo accounts and their test data from the database."""

from __future__ import annotations

import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

from sqlalchemy import or_

from backend.app import DEFAULT_DB_PATH, create_app
from backend.extensions import db
from backend.models import Account, DispatchOffer, DriverProfile, Incident, IncidentEvent, UserProfile

DEMO_USERNAMES = {
    "admin@resq360.local",
    "driver1@resq360.local",
    "driver2@resq360.local",
    "driver3@resq360.local",
    "driver4@resq360.local",
    "driver5@resq360.local",
    "user1@resq360.local",
    "user2@resq360.local",
}


def _resolve_sqlite_path(app) -> Path | None:
    uri = str(app.config.get("SQLALCHEMY_DATABASE_URI") or "")
    if uri.startswith("sqlite:///"):
        return Path(uri[len("sqlite:///"):])
    return DEFAULT_DB_PATH


def main() -> int:
    db_uri = os.environ.get("SQLALCHEMY_DATABASE_URI") or os.environ.get("DATABASE_URL")
    app = create_app({"SQLALCHEMY_DATABASE_URI": db_uri} if db_uri else None)

    with app.app_context():
        # Guard: require at least one OTHER active admin account before removing demo accounts
        other_admins = Account.query.filter(
            Account.role == "admin",
            Account.is_deleted.is_(False),
            ~Account.username.in_(DEMO_USERNAMES),
        ).all()
        if not other_admins:
            print(
                "REFUSED: No other active admin account exists. "
                "Create your own admin first with `python -m backend.create_admin` so you do not lock yourself out.",
                file=sys.stderr,
            )
            return 1

        demo_accounts = Account.query.filter(
            or_(Account.username.in_(DEMO_USERNAMES), Account.email.in_(DEMO_USERNAMES))
        ).all()
        if not demo_accounts:
            print("No seeded demo accounts found. Nothing to delete.")
            return 0

        demo_ids = [a.id for a in demo_accounts]
        demo_incidents = Incident.query.filter(
            or_(Incident.user_id.in_(demo_ids), Incident.assigned_driver_id.in_(demo_ids))
        ).all()
        inc_ids = [i.id for i in demo_incidents]

        offers_count = (
            DispatchOffer.query.filter(
                or_(DispatchOffer.driver_id.in_(demo_ids), DispatchOffer.incident_id.in_(inc_ids) if inc_ids else False)
            ).count()
        )
        events_count = IncidentEvent.query.filter(IncidentEvent.incident_id.in_(inc_ids)).count() if inc_ids else 0

        print("=== Demo Accounts & Test Data Scheduled for Removal ===")
        print(f"Active non-demo admin(s) preserved: {[a.username for a in other_admins]}")
        print(f"Demo accounts ({len(demo_accounts)}):")
        for a in demo_accounts:
            print(f"  - #{a.id} [{a.role}] {a.name} ({a.username})")
        print(f"Related test incidents ({len(demo_incidents)}): {inc_ids}")
        print(f"Related dispatch offers: {offers_count}, incident events: {events_count}")

        confirm = input("Type YES to back up the database and delete these demo accounts: ").strip()
        if confirm != "YES":
            print("Cancelled. No changes made.")
            return 1

        db_path = _resolve_sqlite_path(app)
        if db_path and db_path.exists():
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_path = db_path.with_name(f"{db_path.stem}.backup_{ts}{db_path.suffix}")
            shutil.copy2(db_path, backup_path)
            print(f"Backup created: {backup_path}")

        # Delete dependent rows cleanly
        deleted_offers = 0
        deleted_events = 0
        if inc_ids:
            deleted_events = IncidentEvent.query.filter(IncidentEvent.incident_id.in_(inc_ids)).delete(synchronize_session=False)
            deleted_offers += DispatchOffer.query.filter(DispatchOffer.incident_id.in_(inc_ids)).delete(synchronize_session=False)
        deleted_offers += DispatchOffer.query.filter(DispatchOffer.driver_id.in_(demo_ids)).delete(synchronize_session=False)
        deleted_incidents = Incident.query.filter(Incident.id.in_(inc_ids)).delete(synchronize_session=False) if inc_ids else 0
        DriverProfile.query.filter(DriverProfile.account_id.in_(demo_ids)).delete(synchronize_session=False)
        UserProfile.query.filter(UserProfile.account_id.in_(demo_ids)).delete(synchronize_session=False)
        deleted_accounts = Account.query.filter(Account.id.in_(demo_ids)).delete(synchronize_session=False)
        db.session.commit()

        print("=== Cleanup Summary ===")
        print(
            f"Deleted {deleted_accounts} demo account(s), {deleted_incidents} test incident(s), "
            f"{deleted_offers} dispatch offer(s), {deleted_events} event(s)."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
