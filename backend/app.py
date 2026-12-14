"""RESQ360 Flask backend application."""

from __future__ import annotations

import csv
import json
import math
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Flask, jsonify, redirect, render_template, request, send_from_directory, url_for
from flask_cors import CORS
from flask_login import current_user, login_required, login_user, logout_user
from dotenv import load_dotenv
import requests as http_requests
from sqlalchemy import event, or_, text
from sqlalchemy.engine import Engine
from werkzeug.middleware.proxy_fix import ProxyFix

from backend.agencies import (
    HOSPITAL_TRANSITIONS,
    POLICE_FIRE_TRANSITIONS,
    VALID_AGENCY_TYPES,
    VALID_SPECIALTIES,
    build_user_agency_chips,
    get_hospital_candidates,
    notify_agencies_for_incident,
    recommend_destination_hospital,
    serialize_incident_for_hospital,
    serialize_incident_for_police_fire,
    set_destination_hospital,
)
from backend.chatbot import generate_chat_reply
from backend.dispatch import (
    accept_offer_atomic,
    create_offer_wave,
    get_busy_driver_ids,
    get_driver_status,
    get_offer_timeout_seconds,
    is_driver_online,
    process_pending_escalations,
    start_dispatch_worker,
)
from backend.extensions import db, login_manager
from backend.ml_service import severity_service
from backend.models import (
    Account,
    AgencyAccessLog,
    AgencyNotification,
    AgencyProfile,
    DispatchOffer,
    DriverProfile,
    Incident,
    IncidentEvent,
    UserProfile,
    utcnow_naive,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = ROOT_DIR / "data" / "resq360.db"
RESULTS_DIR = ROOT_DIR / "results"
MODELS_DIR = ROOT_DIR / "models"

VALID_BLOOD_GROUPS = {"A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"}
VALID_EMERGENCY_TYPES = {"Accident", "Medical", "Fire", "Other"}
DRIVER_TRANSITIONS = ["On the way", "Reached", "Hospital", "Closed"]
ACTIVE_EXCLUSIONS = ("Closed", "Cancelled")


def _ensure_schema_columns() -> None:
    """Safely add new columns to existing SQLite tables without dropping data."""
    migrations = [
        ("accounts", "is_deleted", "BOOLEAN DEFAULT 0"),
        ("user_profiles", "allergies", "TEXT"),
        ("user_profiles", "conditions", "TEXT"),
        ("driver_profiles", "vehicle_type", "VARCHAR(40)"),
        ("incidents", "emergency_type", "VARCHAR(40)"),
        ("incidents", "user_note", "TEXT"),
        ("incidents", "destination_hospital_id", "INTEGER"),
        ("incidents", "hospital_status", "VARCHAR(30)"),
        ("incidents", "assigned_at", "DATETIME"),
        ("dispatch_offers", "expires_at", "DATETIME"),
    ]
    for table, col, col_type in migrations:
        rows = db.session.execute(text(f"PRAGMA table_info({table})")).fetchall()
        existing = {row[1] for row in rows}
        if col not in existing:
            db.session.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}"))

    # Remove legacy unique constraint (incident_id, driver_id) on dispatch_offers so multi-round offers work
    idx_rows = db.session.execute(text("PRAGMA index_list('dispatch_offers')")).fetchall()
    has_legacy_uq = any(r[1] == "uq_incident_driver_offer" for r in idx_rows)
    if has_legacy_uq:
        db.session.execute(text("PRAGMA foreign_keys=OFF;"))
        db.session.execute(text("""
            CREATE TABLE dispatch_offers_new (
                id INTEGER NOT NULL PRIMARY KEY,
                incident_id INTEGER NOT NULL REFERENCES incidents (id),
                driver_id INTEGER NOT NULL REFERENCES accounts (id),
                distance_km FLOAT NOT NULL,
                wave INTEGER NOT NULL DEFAULT 1,
                status VARCHAR(20) NOT NULL DEFAULT 'pending',
                created_at DATETIME NOT NULL,
                expires_at DATETIME,
                responded_at DATETIME
            )
        """))
        db.session.execute(text("""
            INSERT INTO dispatch_offers_new (id, incident_id, driver_id, distance_km, wave, status, created_at, expires_at, responded_at)
            SELECT id, incident_id, driver_id, distance_km, wave, status, created_at, expires_at, responded_at FROM dispatch_offers
        """))
        db.session.execute(text("DROP TABLE dispatch_offers"))
        db.session.execute(text("ALTER TABLE dispatch_offers_new RENAME TO dispatch_offers"))
        db.session.execute(text("CREATE INDEX IF NOT EXISTS ix_dispatch_offers_incident_id ON dispatch_offers (incident_id)"))
        db.session.execute(text("CREATE INDEX IF NOT EXISTS ix_dispatch_offers_driver_id ON dispatch_offers (driver_id)"))
        db.session.execute(text("CREATE INDEX IF NOT EXISTS ix_dispatch_offers_status ON dispatch_offers (status)"))
        db.session.execute(text("PRAGMA foreign_keys=ON;"))
    db.session.commit()


@event.listens_for(Engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record) -> None:
    if type(dbapi_connection).__module__.startswith("sqlite3"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA busy_timeout=5000;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.close()


def role_required(*allowed_roles: str):
    """Enforce authenticated session and matching user role."""

    def decorator(fn):
        @wraps(fn)
        @login_required
        def wrapper(*args, **kwargs):
            if current_user.role not in allowed_roles:
                return (
                    jsonify(
                        {
                            "error": "Forbidden",
                            "message": f"Role '{current_user.role}' cannot access this resource. Required: {list(allowed_roles)}.",
                        }
                    ),
                    403,
                )
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def _approximate_area_label(lat: float, lng: float) -> str:
    return f"Zone ({lat:.2f}, {lng:.2f})"


def _serialize_offer(offer: DispatchOffer) -> dict:
    """Serialize offer for a driver WITHOUT exposing victim identity or medical details."""
    inc = offer.incident
    now = utcnow_naive()
    timeout_sec = get_offer_timeout_seconds()
    exp = offer.expires_at or (offer.created_at + timedelta(seconds=timeout_sec))
    rem = max(0, int(math.ceil((exp - now).total_seconds()))) if offer.status == "pending" else 0
    return {
        "offer_id": offer.id,
        "incident_id": inc.id,
        "distance_km": offer.distance_km,
        "wave": offer.wave,
        "status": offer.status,
        "predicted_severity": inc.predicted_severity,
        "dispatch_priority": inc.dispatch_priority,
        "recommended_agencies": json.loads(inc.recommended_agencies),
        "area_label": inc.area_label,
        "approx_lat": round(inc.lat, 2),
        "approx_lng": round(inc.lng, 2),
        "created_at": offer.created_at.isoformat() + "Z",
        "expires_at": exp.isoformat() + "Z",
        "remaining_seconds": rem,
        "offer_timeout_seconds": timeout_sec,
    }


def _serialize_incident_for_user(inc: Incident) -> dict:
    driver_info = None
    if inc.assigned_driver and inc.assigned_driver.driver_profile:
        dp = inc.assigned_driver.driver_profile
        driver_info = {
            "id": inc.assigned_driver.id,
            "name": inc.assigned_driver.name,
            "phone": inc.assigned_driver.phone,
            "vehicle_number": dp.vehicle_number,
            "last_lat": dp.last_lat,
            "last_lng": dp.last_lng,
            "last_seen": dp.last_seen.isoformat() + "Z" if dp.last_seen else None,
        }
    response_time_sec = None
    if inc.assigned_at and inc.created_at:
        response_time_sec = max(0, int((inc.assigned_at - inc.created_at).total_seconds()))

    dest_hosp = None
    if inc.destination_hospital and inc.destination_hospital.agency_profile:
        hp = inc.destination_hospital.agency_profile
        dest_hosp = {
            "id": inc.destination_hospital.id,
            "name": inc.destination_hospital.name,
            "phone": inc.destination_hospital.phone,
            "address": hp.address,
            "lat": hp.lat,
            "lng": hp.lng,
            "hospital_status": inc.hospital_status,
        }

    offers_notified = sum(1 for o in inc.offers if o.status == "pending")
    return {
        "id": inc.id,
        "status": inc.status,
        "lat": inc.lat,
        "lng": inc.lng,
        "accuracy": inc.accuracy,
        "emergency_type": inc.emergency_type,
        "user_note": inc.user_note,
        "destination_hospital": dest_hosp,
        "agency_chips": build_user_agency_chips(inc),
        "offers_notified": offers_notified,
        "total_offers_sent": len(inc.offers),
        "predicted_severity": inc.predicted_severity,
        "severity_probabilities": json.loads(inc.severity_probabilities),
        "dispatch_priority": inc.dispatch_priority,
        "recommended_agencies": json.loads(inc.recommended_agencies),
        "priority_note": "Contextual traffic-impact priority estimate (1-4), not clinical injury severity.",
        "assigned_driver": driver_info,
        "assigned_at": inc.assigned_at.isoformat() + "Z" if inc.assigned_at else None,
        "response_time_sec": response_time_sec,
        "created_at": inc.created_at.isoformat() + "Z",
        "updated_at": inc.updated_at.isoformat() + "Z",
    }


def _serialize_incident_full(inc: Incident) -> dict:
    """Full incident payload with victim medical details — ONLY for assigned driver or admin."""
    base = _serialize_incident_for_user(inc)
    victim = None
    if inc.reporter:
        profile = inc.reporter.user_profile
        victim = {
            "id": inc.reporter.id,
            "name": inc.reporter.name,
            "phone": inc.reporter.phone,
            **(profile.to_dict() if profile else {}),
        }
    base["victim"] = victim
    base["area_label"] = inc.area_label
    base["weather_source"] = inc.weather_source
    base["weather_snapshot"] = json.loads(inc.weather_snapshot)
    base["current_wave"] = inc.current_wave
    base["offer_count"] = len(inc.offers)
    base["dispatch_attempts"] = [
        {
            "id": o.id,
            "driver_id": o.driver_id,
            "driver_name": o.driver.name if o.driver else f"Driver #{o.driver_id}",
            "vehicle_number": (
                o.driver.driver_profile.vehicle_number
                if o.driver and o.driver.driver_profile
                else ""
            ),
            "distance_km": o.distance_km,
            "round": o.wave,
            "offered_at": o.created_at.isoformat() + "Z",
            "expires_at": o.expires_at.isoformat() + "Z" if o.expires_at else None,
            "responded_at": o.responded_at.isoformat() + "Z" if o.responded_at else None,
            "result": o.status,
        }
        for o in sorted(inc.offers, key=lambda x: (x.created_at, x.id))
    ]
    base["agency_notifications"] = [
        {
            "id": n.id,
            "agency_id": n.agency_id,
            "agency_name": n.agency.name if n.agency else f"Agency #{n.agency_id}",
            "agency_type": n.agency_type,
            "distance_km": n.distance_km,
            "status": n.status,
            "is_destination": n.is_destination,
            "created_at": n.created_at.isoformat() + "Z",
            "updated_at": n.updated_at.isoformat() + "Z",
        }
        for n in sorted(inc.agency_notifications, key=lambda x: (x.created_at, x.id))
    ]
    base["timeline"] = [e.to_dict() for e in inc.events]
    return base


def _role_home(role: str) -> str:
    if role == "admin":
        return "/admin"
    if role == "driver":
        return "/driver"
    if role == "hospital":
        return "/hospital"
    if role == "police":
        return "/police"
    if role == "fire":
        return "/fire"
    return "/user"


def page_role_required(*allowed_roles: str):
    """Protect HTML template pages: redirect unauthenticated to /login, wrong role to their own dashboard."""

    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect("/login")
            if current_user.role not in allowed_roles:
                return redirect(_role_home(current_user.role))
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def create_app(test_config: dict | None = None) -> Flask:
    load_dotenv(ROOT_DIR / ".env")
    app = Flask(
        __name__,
        template_folder=str(ROOT_DIR / "templates"),
        static_folder=str(ROOT_DIR / "static"),
    )
    db_uri = os.environ.get("RESQ360_DATABASE_URI") or f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"

    app.config["SECRET_KEY"] = os.environ.get("RESQ360_SECRET_KEY") or os.urandom(32).hex()
    app.config["SQLALCHEMY_DATABASE_URI"] = db_uri
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    if test_config:
        app.config.update(test_config)

    DEFAULT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    CORS(app, supports_credentials=True)
    db.init_app(app)
    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(user_id: str) -> Account | None:
        acc = db.session.get(Account, int(user_id))
        if acc and acc.is_deleted:
            return None
        return acc

    @app.before_request
    def _block_deleted_accounts():
        if current_user.is_authenticated and getattr(current_user, "is_deleted", False):
            logout_user()
            if request.path.startswith("/api/"):
                return jsonify({"error": "Account deactivated or deleted"}), 401
            return redirect("/login")

    @login_manager.unauthorized_handler
    def unauthorized():
        if request.path.startswith("/api/"):
            return jsonify({"error": "Unauthorized", "message": "Authentication required."}), 401
        return redirect("/login")

    with app.app_context():
        db.create_all()
        _ensure_schema_columns()

    start_dispatch_worker(app)

    # ---------------- FRONTEND PAGES ----------------
    @app.get("/manifest.json")
    def web_manifest():
        return send_from_directory(app.static_folder, "manifest.json", mimetype="application/manifest+json")

    @app.get("/")
    def index_page():
        if current_user.is_authenticated:
            return redirect(_role_home(current_user.role))
        return redirect("/login")

    @app.get("/login")
    @app.get("/login.html")
    def login_page():
        if current_user.is_authenticated:
            return redirect(_role_home(current_user.role))
        return render_template("login.html")

    @app.get("/register")
    @app.get("/register.html")
    def register_page():
        if current_user.is_authenticated:
            return redirect(_role_home(current_user.role))
        return render_template("register.html")

    @app.get("/user")
    @app.get("/user.html")
    @page_role_required("user")
    def user_page():
        return render_template("user.html")

    @app.get("/user/profile")
    @page_role_required("user")
    def user_profile_page():
        return render_template("user_profile.html")

    @app.get("/user/hospitals")
    @page_role_required("user")
    def user_hospitals_page():
        return render_template("user_hospitals.html")

    @app.get("/user/first-aid")
    @page_role_required("user")
    def user_first_aid_page():
        return render_template("user_first_aid.html")

    @app.get("/user/history")
    @page_role_required("user")
    def user_history_page():
        return render_template("user_history.html")

    @app.get("/driver")
    @app.get("/driver.html")
    @page_role_required("driver")
    def driver_page():
        return render_template("driver.html")

    @app.get("/driver/history")
    @page_role_required("driver")
    def driver_history_page():
        return render_template("driver_history.html")

    @app.get("/admin")
    @app.get("/admin.html")
    @page_role_required("admin")
    def admin_page():
        return render_template("admin.html")

    @app.get("/admin/ml-insights")
    @page_role_required("admin")
    def admin_ml_insights_page():
        return render_template("admin_ml.html")

    @app.get("/admin/drivers")
    @page_role_required("admin")
    def admin_drivers_page():
        return render_template("admin_drivers.html")

    @app.get("/admin/users")
    @page_role_required("admin")
    def admin_users_page():
        return render_template("admin_users.html")

    @app.get("/admin/agencies")
    @page_role_required("admin")
    def admin_agencies_page():
        return render_template("admin_agencies.html")

    @app.get("/hospital")
    @page_role_required("hospital")
    def hospital_page():
        return render_template("hospital.html")

    @app.get("/police")
    @page_role_required("police")
    def police_page():
        return render_template("police_fire.html", agency_role="police", agency_title="Police Dispatch")

    @app.get("/fire")
    @page_role_required("fire")
    def fire_page():
        return render_template("police_fire.html", agency_role="fire", agency_title="Fire & Rescue")

    @app.get("/admin/results/<path:filename>")
    @role_required("admin")
    def admin_result_image(filename: str):
        if not filename.lower().endswith(".png"):
            return jsonify({"error": "Only PNG chart files are served"}), 400
        return send_from_directory(str(RESULTS_DIR), filename)

    @app.get("/health")
    def health():
        return jsonify(
            {
                "status": "ok",
                "model_loaded": severity_service.model is not None,
                "model_name": severity_service.model_name,
            }
        )

    # ---------------- AUTH ----------------
    @app.post("/api/register")
    def register():
        data = request.get_json(silent=True) or {}
        required = [
            "name",
            "age",
            "address",
            "blood_group",
            "emergency_contact_name",
            "emergency_contact_phone",
            "password",
        ]
        missing = [f for f in required if data.get(f) in (None, "")]
        if missing:
            return jsonify({"error": "Validation error", "missing_fields": missing}), 400

        name = str(data["name"]).strip()
        address = str(data["address"]).strip()
        blood_group = str(data["blood_group"]).strip().upper()
        ec_name = str(data["emergency_contact_name"]).strip()
        ec_phone = str(data["emergency_contact_phone"]).strip()
        password = str(data["password"])
        medical_notes = str(data.get("medical_notes") or "").strip() or None
        email = str(data.get("email") or "").strip().lower() or None
        phone = str(data.get("phone") or "").strip() or None

        try:
            age = int(data["age"])
        except (TypeError, ValueError):
            return jsonify({"error": "age must be an integer"}), 400
        if not (1 <= age <= 120):
            return jsonify({"error": "age must be between 1 and 120"}), 400
        if blood_group not in VALID_BLOOD_GROUPS:
            return jsonify({"error": f"blood_group must be one of {sorted(VALID_BLOOD_GROUPS)}"}), 400
        if len(password) < 6:
            return jsonify({"error": "password must be at least 6 characters"}), 400
        if not re.match(r"^[0-9+\-\s()]{7,20}$", ec_phone):
            return jsonify({"error": "emergency_contact_phone format is invalid"}), 400

        raw_username = str(data.get("username") or email or phone or name).strip().lower()
        username = re.sub(r"\s+", "_", raw_username)

        if Account.query.filter_by(username=username).first():
            return jsonify({"error": "An account with this username/email already exists"}), 409
        if email and Account.query.filter_by(email=email).first():
            return jsonify({"error": "An account with this email already exists"}), 409

        account = Account(
            username=username,
            email=email,
            phone=phone,
            name=name,
            role="user",
        )
        account.set_password(password)
        db.session.add(account)
        db.session.flush()

        profile = UserProfile(
            account_id=account.id,
            age=age,
            address=address,
            blood_group=blood_group,
            emergency_contact_name=ec_name,
            emergency_contact_phone=ec_phone,
            medical_notes=medical_notes,
        )
        db.session.add(profile)
        db.session.commit()

        login_user(account)
        return jsonify({"message": "User registered", "user": account.to_basic_dict()}), 201

    @app.post("/api/login")
    def login():
        data = request.get_json(silent=True) or {}
        identifier = str(
            data.get("identifier")
            or data.get("email")
            or data.get("username")
            or data.get("phone")
            or data.get("name")
            or ""
        ).strip()
        password = str(data.get("password") or "")

        if not identifier or not password:
            return jsonify({"error": "identifier and password are required"}), 400

        norm = identifier.lower()
        account = (
            Account.query.filter(
                (Account.username == norm)
                | (Account.email == norm)
                | (Account.phone == identifier)
                | (Account.name == identifier)
            )
            .first()
        )
        if not account or not account.check_password(password):
            return jsonify({"error": "Invalid credentials"}), 401
        if account.is_deleted:
            return jsonify({"error": "Account has been deleted or deactivated"}), 403

        login_user(account)
        return jsonify({"message": "Logged in", "user": account.to_basic_dict()})

    @app.post("/api/logout")
    @login_required
    def logout():
        logout_user()
        return jsonify({"message": "Logged out"})

    @app.get("/api/me")
    @login_required
    def me():
        return jsonify({"user": current_user.to_basic_dict()})

    # ---------------- DRIVER ----------------
    @app.post("/api/driver/location")
    @role_required("driver")
    def driver_location():
        data = request.get_json(silent=True) or {}
        try:
            lat = float(data["lat"])
            lng = float(data["lng"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"error": "Valid numeric lat and lng are required"}), 400

        if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
            return jsonify({"error": "Coordinates out of range"}), 400

        dp = current_user.driver_profile
        dp.last_lat = lat
        dp.last_lng = lng
        dp.last_seen = utcnow_naive()
        db.session.commit()

        process_pending_escalations()
        return jsonify({"message": "Location updated", "driver": dp.to_dict()})

    @app.post("/api/driver/availability")
    @role_required("driver")
    def driver_availability():
        data = request.get_json(silent=True) or {}
        if "is_available" not in data or not isinstance(data["is_available"], bool):
            return jsonify({"error": "Boolean field is_available is required"}), 400

        dp = current_user.driver_profile
        dp.is_available = data["is_available"]
        if dp.is_available:
            dp.last_seen = utcnow_naive()
        db.session.commit()
        return jsonify({"message": "Availability updated", "driver": dp.to_dict()})

    @app.get("/api/driver/offers")
    @role_required("driver")
    def driver_offers():
        process_pending_escalations()
        offers = (
            DispatchOffer.query.filter_by(driver_id=current_user.id, status="pending")
            .order_by(DispatchOffer.created_at.desc())
            .all()
        )
        active_inc = (
            Incident.query.filter(
                Incident.assigned_driver_id == current_user.id,
                Incident.status.notin_(ACTIVE_EXCLUSIONS),
            )
            .order_by(Incident.updated_at.desc())
            .first()
        )
        today_start = utcnow_naive().replace(hour=0, minute=0, second=0, microsecond=0)
        total_completed = Incident.query.filter(
            Incident.assigned_driver_id == current_user.id,
            Incident.status == "Closed",
        ).count()
        today_completed = Incident.query.filter(
            Incident.assigned_driver_id == current_user.id,
            Incident.status == "Closed",
            Incident.updated_at >= today_start,
        ).count()
        return jsonify(
            {
                "offers": [_serialize_offer(o) for o in offers],
                "active_incident": _serialize_incident_full(active_inc) if active_inc else None,
                "stats": {
                    "today_completed": today_completed,
                    "total_completed": total_completed,
                },
            }
        )

    @app.get("/api/driver/history")
    @role_required("driver")
    def driver_history():
        trips = (
            Incident.query.filter(
                Incident.assigned_driver_id == current_user.id,
                Incident.status.in_(ACTIVE_EXCLUSIONS),
            )
            .order_by(Incident.updated_at.desc())
            .all()
        )
        return jsonify({"trips": [_serialize_incident_full(t) for t in trips]})

    @app.post("/api/driver/offers/<int:incident_id>/accept")
    @role_required("driver")
    def accept_offer(incident_id: int):
        process_pending_escalations()
        ok, message, status_code = accept_offer_atomic(incident_id=incident_id, driver_id=current_user.id)
        if not ok:
            return jsonify({"error": message}), status_code

        incident = db.session.get(Incident, incident_id)
        try:
            notify_agencies_for_incident(incident)
            if not incident.destination_hospital_id:
                recommend_destination_hospital(incident)
            db.session.commit()
        except Exception:
            db.session.rollback()
        return jsonify({"message": message, "incident": _serialize_incident_full(incident)}), 200

    @app.post("/api/driver/offers/<int:incident_id>/decline")
    @role_required("driver")
    def decline_offer(incident_id: int):
        offer = DispatchOffer.query.filter_by(
            incident_id=incident_id, driver_id=current_user.id, status="pending"
        ).first()
        if not offer:
            return jsonify({"error": "No pending offer found for this incident"}), 404

        offer.status = "declined"
        offer.responded_at = utcnow_naive()
        db.session.commit()

        # Check immediately if all offers in wave are now declined -> escalate
        process_pending_escalations()
        return jsonify({"message": "Offer declined", "incident_id": incident_id})

    # ---------------- SOS & INCIDENTS ----------------
    @app.post("/api/sos")
    @role_required("user")
    def create_sos():
        # Rate limit: max 1 active incident per user
        existing_active = Incident.query.filter(
            Incident.user_id == current_user.id,
            Incident.status.notin_(ACTIVE_EXCLUSIONS),
        ).first()
        if existing_active:
            return (
                jsonify(
                    {
                        "error": "Active SOS already exists",
                        "message": "You already have an active incident. Cancel or close it before creating another.",
                        "active_incident_id": existing_active.id,
                        "status": existing_active.status,
                    }
                ),
                429,
            )

        data = request.get_json(silent=True) or {}
        try:
            lat = float(data["lat"])
            lng = float(data["lng"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"error": "Valid numeric lat and lng are required"}), 400

        if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
            return jsonify({"error": "Coordinates out of range"}), 400

        accuracy = None
        if data.get("accuracy") is not None:
            try:
                accuracy = float(data["accuracy"])
            except (TypeError, ValueError):
                return jsonify({"error": "accuracy must be numeric"}), 400

        pred = severity_service.predict_incident(lat=lat, lng=lng, state="Unknown")

        incident = Incident(
            user_id=current_user.id,
            lat=lat,
            lng=lng,
            accuracy=accuracy,
            area_label=_approximate_area_label(lat, lng),
            status="Reported",
            predicted_severity=pred["predicted_severity"],
            severity_probabilities=json.dumps(pred["probabilities"]),
            dispatch_priority=pred["dispatch_priority"],
            recommended_agencies=json.dumps(pred["recommended_agencies"]),
            weather_source=pred["weather_source"],
            weather_snapshot=json.dumps(pred["weather_snapshot"]),
        )
        db.session.add(incident)
        db.session.flush()
        db.session.add(
            IncidentEvent(
                incident_id=incident.id,
                status="Reported",
                actor_role="user",
                note=f"SOS triggered ({pred['dispatch_priority']} priority estimate)",
            )
        )

        offers = create_offer_wave(incident, wave=1)
        try:
            notify_agencies_for_incident(incident)
        except Exception:
            pass
        db.session.commit()

        return (
            jsonify(
                {
                    "message": "SOS reported",
                    "incident": _serialize_incident_for_user(incident),
                    "offers_sent": len(offers),
                }
            ),
            201,
        )

    @app.post("/api/sos/<int:incident_id>/cancel")
    @role_required("user", "admin")
    def cancel_sos(incident_id: int):
        incident = db.session.get(Incident, incident_id)
        if not incident:
            return jsonify({"error": "Incident not found"}), 404
        if current_user.role == "user" and incident.user_id != current_user.id:
            return jsonify({"error": "Forbidden"}), 403
        if incident.status in ACTIVE_EXCLUSIONS:
            return jsonify({"error": f"Incident is already {incident.status}"}), 400

        now = utcnow_naive()
        incident.status = "Cancelled"
        incident.updated_at = now
        for offer in incident.offers:
            if offer.status == "pending":
                offer.status = "expired"
                offer.responded_at = now
        if incident.assigned_driver and incident.assigned_driver.driver_profile:
            incident.assigned_driver.driver_profile.is_available = True
        db.session.add(
            IncidentEvent(
                incident_id=incident.id,
                status="Cancelled",
                actor_role=current_user.role,
                note="Incident cancelled",
                created_at=now,
            )
        )

        db.session.commit()
        return jsonify({"message": "Incident cancelled", "incident": _serialize_incident_for_user(incident)})

    @app.get("/api/incidents/my")
    @role_required("user")
    def my_incidents():
        process_pending_escalations()
        latest = (
            Incident.query.filter_by(user_id=current_user.id)
            .order_by(Incident.created_at.desc())
            .first()
        )
        return jsonify({"incident": _serialize_incident_for_user(latest) if latest else None})

    @app.get("/api/incidents/my/history")
    @role_required("user")
    def my_incident_history():
        process_pending_escalations()
        items = (
            Incident.query.filter_by(user_id=current_user.id)
            .order_by(Incident.created_at.desc())
            .all()
        )
        return jsonify({"incidents": [_serialize_incident_for_user(i) for i in items]})

    @app.patch("/api/sos/<int:incident_id>/details")
    @role_required("user")
    def update_sos_details(incident_id: int):
        incident = db.session.get(Incident, incident_id)
        if not incident:
            return jsonify({"error": "Incident not found"}), 404
        if incident.user_id != current_user.id:
            return jsonify({"error": "Forbidden"}), 403
        if incident.status in ACTIVE_EXCLUSIONS:
            return jsonify({"error": f"Cannot update incident in {incident.status} state"}), 400

        data = request.get_json(silent=True) or {}
        if "emergency_type" in data:
            et = data["emergency_type"]
            if et is not None and et != "":
                et_str = str(et).strip().title()
                if et_str not in VALID_EMERGENCY_TYPES:
                    return jsonify({"error": f"emergency_type must be one of {sorted(VALID_EMERGENCY_TYPES)}"}), 400
                incident.emergency_type = et_str
            else:
                incident.emergency_type = None

        if "user_note" in data:
            note = str(data["user_note"] or "").strip()
            incident.user_note = note[:500] if note else None

        incident.updated_at = utcnow_naive()
        try:
            notify_agencies_for_incident(incident)
        except Exception:
            pass
        db.session.commit()
        return jsonify({"message": "Incident details updated", "incident": _serialize_incident_for_user(incident)})

    @app.get("/api/profile")
    @role_required("user")
    def get_user_profile():
        return jsonify({"user": current_user.to_basic_dict()})

    @app.put("/api/profile")
    @role_required("user")
    def update_user_profile():
        data = request.get_json(silent=True) or {}
        profile = current_user.user_profile
        if not profile:
            return jsonify({"error": "User profile not found"}), 404

        name = str(data.get("name") or current_user.name).strip()
        address = str(data.get("address") or profile.address).strip()
        blood_group = str(data.get("blood_group") or profile.blood_group).strip().upper()
        ec_name = str(data.get("emergency_contact_name") or profile.emergency_contact_name).strip()
        ec_phone = str(data.get("emergency_contact_phone") or profile.emergency_contact_phone).strip()

        if not name or not address or not ec_name:
            return jsonify({"error": "name, address, and emergency_contact_name cannot be empty"}), 400

        try:
            age = int(data.get("age", profile.age))
        except (TypeError, ValueError):
            return jsonify({"error": "age must be an integer"}), 400
        if not (1 <= age <= 120):
            return jsonify({"error": "age must be between 1 and 120"}), 400
        if blood_group not in VALID_BLOOD_GROUPS:
            return jsonify({"error": f"blood_group must be one of {sorted(VALID_BLOOD_GROUPS)}"}), 400
        if not re.match(r"^[0-9+\-\s()]{7,20}$", ec_phone):
            return jsonify({"error": "emergency_contact_phone format is invalid"}), 400

        current_user.name = name
        if "phone" in data:
            current_user.phone = str(data.get("phone") or "").strip() or None
        profile.age = age
        profile.address = address
        profile.blood_group = blood_group
        profile.emergency_contact_name = ec_name
        profile.emergency_contact_phone = ec_phone
        if "allergies" in data:
            profile.allergies = str(data.get("allergies") or "").strip() or None
        if "conditions" in data:
            profile.conditions = str(data.get("conditions") or "").strip() or None
        if "medical_notes" in data:
            profile.medical_notes = str(data.get("medical_notes") or "").strip() or None

        db.session.commit()
        return jsonify({"message": "Medical ID updated", "user": current_user.to_basic_dict()})

    app.config.setdefault("HOSPITALS_CACHE", {})
    HOSPITALS_CACHE_TTL_SEC = 600  # 10 minutes
    OVERPASS_MIRRORS = [
        "https://overpass.private.coffee/api/interpreter",
        "https://overpass-api.de/api/interpreter",
        "https://z.overpass-api.de/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
    ]
    NOMINATIM_LOCK = threading.Lock()
    NOMINATIM_STATE = {"last_call": 0.0}

    def _query_single_overpass(endpoint: str, query: str) -> tuple[list[dict] | None, str, str | None]:
        headers = {"User-Agent": "RESQ360-student-project"}
        try:
            resp = http_requests.post(
                endpoint,
                data={"data": query},
                headers=headers,
                timeout=30,
            )
            if resp.status_code != 200:
                return None, endpoint, f"HTTP {resp.status_code}"
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "json" not in ctype and not resp.text.lstrip().startswith("{"):
                return None, endpoint, "Non-JSON response"
            payload = resp.json()
            if payload.get("error"):
                return None, endpoint, str(payload["error"])
            if payload.get("remark") and "runtime error" in str(payload["remark"]).lower():
                return None, endpoint, str(payload["remark"])
            return payload.get("elements", []), endpoint, None
        except http_requests.Timeout:
            return None, endpoint, "Timeout (30s)"
        except Exception as exc:
            return None, endpoint, f"{type(exc).__name__}: {exc}"

    def _query_overpass_parallel(lat: float, lng: float, radius_m: int) -> tuple[list[dict] | None, str | None, str | None]:
        """Query public Overpass mirrors concurrently and return the first valid response."""
        query = f'[out:json][timeout:35];nwr["amenity"="hospital"](around:{radius_m},{lat},{lng});out center tags 200;'
        errors = []
        pool = ThreadPoolExecutor(max_workers=len(OVERPASS_MIRRORS))
        futures = {pool.submit(_query_single_overpass, url, query): url for url in OVERPASS_MIRRORS}
        try:
            for fut in as_completed(futures, timeout=32):
                elements, mirror_url, err = fut.result()
                if elements is not None:
                    for other in futures:
                        if not other.done():
                            other.cancel()
                    return elements, mirror_url, None
                errors.append(f"{mirror_url}: {err}")
        except Exception as exc:
            errors.append(str(exc))
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return None, None, "; ".join(errors) or "All Overpass mirrors failed"

    def _query_nominatim_hospitals(lat: float, lng: float, radius_m: int) -> tuple[list[dict] | None, str | None]:
        """Fallback: query Nominatim bounded viewbox for hospitals (max 1 req/sec)."""
        from backend.dispatch import haversine_km

        with NOMINATIM_LOCK:
            wait = 1.0 - (time.monotonic() - NOMINATIM_STATE["last_call"])
            if wait > 0:
                time.sleep(wait)
            NOMINATIM_STATE["last_call"] = time.monotonic()

        delta_lat = radius_m / 111000.0
        delta_lng = radius_m / (111000.0 * max(0.2, math.cos(math.radians(lat))))
        params = {
            "q": "hospital",
            "format": "jsonv2",
            "limit": 50,
            "viewbox": f"{lng - delta_lng:.5f},{lat + delta_lat:.5f},{lng + delta_lng:.5f},{lat - delta_lat:.5f}",
            "bounded": 1,
            "addressdetails": 1,
            "extratags": 1,
        }
        try:
            resp = http_requests.get(
                "https://nominatim.openstreetmap.org/search",
                params=params,
                headers={"User-Agent": "RESQ360-student-project"},
                timeout=12,
            )
            if resp.status_code != 200:
                return None, f"Nominatim HTTP {resp.status_code}"
            items = resp.json()
            if not isinstance(items, list):
                return None, "Nominatim returned unexpected format"
            parsed: list[dict] = []
            seen = set()
            for item in items:
                h_lat = float(item["lat"])
                h_lng = float(item["lon"])
                name = (item.get("name") or "").strip() or (item.get("display_name") or "").split(",")[0].strip() or "Unnamed hospital"
                key = (name.lower(), round(h_lat, 4), round(h_lng, 4))
                if key in seen:
                    continue
                seen.add(key)
                extratags = item.get("extratags") or {}
                phone = extratags.get("phone") or extratags.get("contact:phone") or None
                dist = haversine_km(lat, lng, h_lat, h_lng)
                if dist > (radius_m / 1000.0):
                    continue
                parsed.append(
                    {
                        "name": name,
                        "lat": h_lat,
                        "lng": h_lng,
                        "distance_km": round(dist, 3),
                        "phone": str(phone).strip() if phone else None,
                        "address": item.get("display_name") or None,
                    }
                )
            parsed.sort(key=lambda h: (h["distance_km"], h["name"].lower(), h["lat"], h["lng"]))
            return parsed, None
        except Exception as exc:
            return None, f"Nominatim failed: {type(exc).__name__}"

    def _lookup_hospitals_data(lat: float, lng: float, explicit_radius: str | None = None) -> tuple[dict, int]:
        if explicit_radius is not None:
            try:
                radius_m = min(max(int(explicit_radius), 1000), 20000)
            except ValueError:
                return {"error": "radius must be an integer in meters"}, 400
        else:
            radius_m = 20000

        cache: dict = app.config["HOSPITALS_CACHE"]
        cache_key = (round(lat, 2), round(lng, 2), radius_m)
        now_ts = time.time()
        cached = cache.get(cache_key)
        if cached and (now_ts - cached["ts"]) < HOSPITALS_CACHE_TTL_SEC:
            return {**cached["data"], "cached": True}, 200

        from backend.dispatch import haversine_km

        hospitals: list[dict] = []
        searched_radius_m = radius_m
        max_km = radius_m / 1000.0
        used_source = None
        last_err = None

        elements, mirror_url, err = _query_overpass_parallel(lat, lng, radius_m)
        if elements is None:
            last_err = err
        else:
            seen = set()
            parsed: list[dict] = []
            for el in elements:
                tags = el.get("tags") or {}
                raw_name = (tags.get("name") or "").strip()
                name = raw_name if raw_name else "Unnamed hospital"
                h_lat = el.get("lat") or (el.get("center") or {}).get("lat")
                h_lng = el.get("lon") or (el.get("center") or {}).get("lon")
                if h_lat is None or h_lng is None:
                    continue
                key = (name.lower(), round(float(h_lat), 4), round(float(h_lng), 4))
                if key in seen:
                    continue
                seen.add(key)

                addr_parts = [
                    tags.get("addr:full"),
                    tags.get("addr:street"),
                    tags.get("addr:city"),
                ]
                address = ", ".join(p.strip() for p in addr_parts if p and str(p).strip()) or None
                phone = tags.get("phone") or tags.get("contact:phone") or None
                dist = haversine_km(lat, lng, float(h_lat), float(h_lng))
                if dist > max_km:
                    continue

                parsed.append(
                    {
                        "name": name,
                        "lat": float(h_lat),
                        "lng": float(h_lng),
                        "distance_km": round(dist, 3),
                        "phone": str(phone).strip() if phone else None,
                        "address": address,
                    }
                )

            parsed.sort(key=lambda h: (h["distance_km"], h["name"].lower(), h["lat"], h["lng"]))
            hospitals = parsed[:200]
            used_source = f"OpenStreetMap Overpass API ({mirror_url})"

        if used_source is None and last_err is not None:
            nom_hospitals, nom_err = _query_nominatim_hospitals(lat, lng, radius_m)
            if nom_hospitals is not None:
                hospitals = nom_hospitals[:200]
                used_source = "OpenStreetMap Nominatim API (fallback - limited coverage)"
            else:
                if cached:
                    return {**cached["data"], "cached": True, "stale_fallback": True}, 200
                return {"error": f"Hospital lookup unavailable ({last_err}; {nom_err})"}, 502

        result_payload = {
            "hospitals": hospitals,
            "searched_radius_km": round(searched_radius_m / 1000, 1),
            "source": used_source or "OpenStreetMap Overpass API",
        }
        cache[cache_key] = {"ts": now_ts, "data": result_payload}
        return {**result_payload, "cached": False}, 200

    @app.get("/api/hospitals/nearby")
    @role_required("user")
    def nearby_hospitals():
        try:
            lat = float(request.args["lat"])
            lng = float(request.args["lng"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"error": "Valid numeric lat and lng query parameters are required"}), 400
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
            return jsonify({"error": "Coordinates out of range"}), 400

        payload, code = _lookup_hospitals_data(lat, lng, request.args.get("radius"))
        return jsonify(payload), code

    app.config.setdefault("CHAT_RATE_LIMITS", {})

    @app.post("/api/chat")
    @role_required("user")
    def user_chat():
        data = request.get_json(silent=True) or {}
        raw_msg = data.get("message")
        if not isinstance(raw_msg, str) or not raw_msg.strip():
            return jsonify({"error": "Message is required"}), 400
        msg = raw_msg.strip()
        if len(msg) > 300:
            return jsonify({"error": "Message exceeds 300 characters"}), 400

        # Rate limit: 30 messages/minute/user
        now_ts = time.time()
        buckets: dict = app.config["CHAT_RATE_LIMITS"]
        user_hits = [ts for ts in buckets.get(current_user.id, []) if now_ts - ts < 60.0]
        if len(user_hits) >= 30:
            buckets[current_user.id] = user_hits
            return jsonify({"error": "Rate limit exceeded (max 30 messages per minute). Please wait a moment."}), 429
        user_hits.append(now_ts)
        buckets[current_user.id] = user_hits

        user_lat = None
        user_lng = None
        if data.get("lat") is not None and data.get("lng") is not None:
            try:
                lat_f = float(data["lat"])
                lng_f = float(data["lng"])
                if -90.0 <= lat_f <= 90.0 and -180.0 <= lng_f <= 180.0:
                    user_lat, user_lng = lat_f, lng_f
            except (TypeError, ValueError):
                pass

        result = generate_chat_reply(
            user_account=current_user,
            raw_message=msg,
            user_lat=user_lat,
            user_lng=user_lng,
            hospital_lookup_fn=lambda la, ln: _lookup_hospitals_data(la, ln)[0],
        )
        return jsonify(result), 200

    @app.get("/api/incidents")
    @role_required("admin")
    def all_incidents():
        process_pending_escalations()
        incidents = Incident.query.order_by(
            Incident.predicted_severity.desc(), Incident.created_at.desc()
        ).all()
        drivers = (
            db.session.query(Account, DriverProfile)
            .join(DriverProfile, DriverProfile.account_id == Account.id)
            .filter(Account.role == "driver", Account.is_deleted.is_(False))
            .order_by(Account.id.asc())
            .all()
        )
        busy_ids = get_busy_driver_ids()
        now = utcnow_naive()
        driver_list = []
        for acc, dp in drivers:
            st = get_driver_status(acc, dp, busy_ids=busy_ids, now=now)
            driver_list.append(
                {
                    "id": acc.id,
                    "name": acc.name,
                    "email": acc.email,
                    "phone": acc.phone,
                    **dp.to_dict(),
                    "status": st,
                    "is_online": st == "Online",
                    "is_busy": st == "Busy",
                }
            )
        serialized = [_serialize_incident_full(i) for i in incidents]
        resp_times = [i["response_time_sec"] for i in serialized if i.get("response_time_sec") is not None]
        avg_resp = round(sum(resp_times) / len(resp_times), 1) if resp_times else None
        agency_rows = (
            db.session.query(Account.role)
            .filter(Account.role.in_(list(VALID_AGENCY_TYPES)), Account.is_deleted.is_(False))
            .all()
        )
        agency_counts = {"hospital": 0, "police": 0, "fire": 0}
        for (r_name,) in agency_rows:
            if r_name in agency_counts:
                agency_counts[r_name] += 1
        return jsonify(
            {
                "incidents": serialized,
                "drivers": driver_list,
                "agency_counts": agency_counts,
                "avg_response_time_sec": avg_resp,
            }
        )

    @app.post("/api/admin/incidents/<int:incident_id>/assign")
    @role_required("admin")
    def admin_assign_incident(incident_id: int):
        incident = db.session.get(Incident, incident_id)
        if not incident:
            return jsonify({"error": "Incident not found"}), 404
        if incident.status in ACTIVE_EXCLUSIONS:
            return jsonify({"error": f"Cannot assign incident in {incident.status} state"}), 400

        data = request.get_json(silent=True) or {}
        try:
            driver_id = int(data["driver_id"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"error": "Valid integer driver_id is required"}), 400

        driver_acc = db.session.get(Account, driver_id)
        if not driver_acc or driver_acc.role != "driver" or driver_acc.is_deleted or not driver_acc.driver_profile:
            return jsonify({"error": "Driver not found"}), 404

        now = utcnow_naive()
        busy_ids = get_busy_driver_ids()
        if driver_id in busy_ids and incident.assigned_driver_id != driver_id:
            return jsonify({"error": "This driver is currently busy on another active incident, please choose another driver"}), 409
        if not is_driver_online(driver_acc.driver_profile, now=now):
            return jsonify({"error": "This driver just went offline, please choose another driver"}), 409

        if incident.assigned_driver_id and incident.assigned_driver_id != driver_id:
            prev_driver = db.session.get(Account, incident.assigned_driver_id)
            if prev_driver and prev_driver.driver_profile:
                prev_driver.driver_profile.is_available = True

        incident.assigned_driver_id = driver_id
        incident.status = "Assigned"
        if incident.assigned_at is None:
            incident.assigned_at = now
        incident.updated_at = now
        driver_acc.driver_profile.is_available = False

        for offer in incident.offers:
            if offer.status == "pending":
                offer.status = "expired"
                offer.responded_at = now

        db.session.add(
            IncidentEvent(
                incident_id=incident.id,
                status="Assigned",
                actor_role="admin",
                note=f"Manual override assigned to {driver_acc.name} ({driver_acc.driver_profile.vehicle_number})",
                created_at=now,
            )
        )
        try:
            notify_agencies_for_incident(incident)
            if not incident.destination_hospital_id:
                recommend_destination_hospital(incident, actor_role="admin")
        except Exception:
            pass
        db.session.commit()
        return jsonify({"message": "Driver assigned by admin", "incident": _serialize_incident_full(incident)})

    @app.get("/api/admin/drivers")
    @role_required("admin")
    def admin_list_drivers():
        rows = (
            db.session.query(Account, DriverProfile)
            .join(DriverProfile, DriverProfile.account_id == Account.id)
            .filter(Account.role == "driver", Account.is_deleted.is_(False))
            .order_by(Account.id.desc())
            .all()
        )
        busy_ids = get_busy_driver_ids()
        now = utcnow_naive()
        drivers = []
        for acc, dp in rows:
            st = get_driver_status(acc, dp, busy_ids=busy_ids, now=now)
            drivers.append(
                {
                    "id": acc.id,
                    "name": acc.name,
                    "username": acc.username,
                    "email": acc.email,
                    "phone": acc.phone,
                    **dp.to_dict(),
                    "status": st,
                    "is_online": st == "Online",
                    "is_busy": st == "Busy",
                }
            )
        return jsonify({"drivers": drivers})

    @app.post("/api/admin/drivers")
    @role_required("admin")
    def admin_create_driver():
        data = request.get_json(silent=True) or {}
        name = str(data.get("name") or "").strip()
        phone = str(data.get("phone") or "").strip()
        raw_user = str(data.get("username") or data.get("email") or "").strip().lower()
        email = str(data.get("email") or "").strip().lower() or (raw_user if "@" in raw_user else None)
        vehicle_number = str(data.get("vehicle_number") or "").strip().upper()
        vehicle_type = str(data.get("vehicle_type") or "").strip() or None
        password = str(data.get("password") or "")

        missing = [
            f
            for f, v in (
                ("name", name),
                ("phone", phone),
                ("username/email", raw_user),
                ("vehicle_number", vehicle_number),
                ("password", password),
            )
            if not v
        ]
        if missing:
            return jsonify({"error": "Validation error", "missing_fields": missing}), 400
        if len(password) < 6:
            return jsonify({"error": "password must be at least 6 characters"}), 400
        if not re.match(r"^[0-9+\-\s()]{7,20}$", phone):
            return jsonify({"error": "phone format is invalid"}), 400

        username = re.sub(r"\s+", "_", raw_user)
        if Account.query.filter_by(username=username).first():
            return jsonify({"error": "Username already exists"}), 409
        if email and Account.query.filter_by(email=email).first():
            return jsonify({"error": "Email already exists"}), 409
        if DriverProfile.query.filter_by(vehicle_number=vehicle_number).first():
            return jsonify({"error": "Vehicle number already registered"}), 409

        account = Account(
            username=username,
            email=email,
            phone=phone,
            name=name,
            role="driver",
        )
        account.set_password(password)
        db.session.add(account)
        db.session.flush()

        dp = DriverProfile(
            account_id=account.id,
            vehicle_number=vehicle_number,
            vehicle_type=vehicle_type,
            is_available=False,
            last_lat=None,
            last_lng=None,
            last_seen=None,
        )
        db.session.add(dp)
        db.session.commit()

        return (
            jsonify(
                {
                    "message": "Driver created",
                    "driver": {
                        "id": account.id,
                        "name": account.name,
                        "username": account.username,
                        "email": account.email,
                        "phone": account.phone,
                        "role": account.role,
                        **dp.to_dict(),
                    },
                }
            ),
            201,
        )

    @app.patch("/api/admin/drivers/<int:driver_id>")
    @role_required("admin")
    def admin_edit_driver(driver_id: int):
        account = db.session.get(Account, driver_id)
        if not account or account.is_deleted:
            return jsonify({"error": "Driver not found"}), 404
        if account.role != "driver" or not account.driver_profile:
            return jsonify({"error": "Only driver accounts can be edited here"}), 403

        data = request.get_json(silent=True) or {}
        dp = account.driver_profile

        if "name" in data:
            name = str(data["name"] or "").strip()
            if not name:
                return jsonify({"error": "name cannot be empty"}), 400
            account.name = name

        if "phone" in data:
            phone = str(data["phone"] or "").strip()
            if not re.match(r"^[0-9+\-\s()]{7,20}$", phone):
                return jsonify({"error": "phone format is invalid"}), 400
            account.phone = phone

        if "username" in data and str(data["username"] or "").strip():
            new_user = re.sub(r"\s+", "_", str(data["username"]).strip().lower())
            dup = Account.query.filter(Account.username == new_user, Account.id != account.id).first()
            if dup:
                return jsonify({"error": "Username already exists"}), 409
            account.username = new_user

        if "email" in data and data["email"] is not None:
            new_email = str(data["email"]).strip().lower() or None
            if new_email:
                dup = Account.query.filter(Account.email == new_email, Account.id != account.id).first()
                if dup:
                    return jsonify({"error": "Email already exists"}), 409
            account.email = new_email

        if "vehicle_number" in data:
            vnum = str(data["vehicle_number"] or "").strip().upper()
            if not vnum:
                return jsonify({"error": "vehicle_number cannot be empty"}), 400
            dup = DriverProfile.query.filter(
                DriverProfile.vehicle_number == vnum,
                DriverProfile.account_id != account.id,
            ).first()
            if dup:
                return jsonify({"error": "Vehicle number already registered"}), 409
            dp.vehicle_number = vnum

        if "vehicle_type" in data:
            dp.vehicle_type = str(data["vehicle_type"] or "").strip() or None

        new_pw = str(data.get("password") or "")
        if new_pw:
            if len(new_pw) < 6:
                return jsonify({"error": "password must be at least 6 characters"}), 400
            account.set_password(new_pw)

        db.session.commit()
        return jsonify(
            {
                "message": "Driver updated",
                "driver": {
                    "id": account.id,
                    "name": account.name,
                    "username": account.username,
                    "email": account.email,
                    "phone": account.phone,
                    "role": account.role,
                    **dp.to_dict(),
                },
            }
        )

    @app.delete("/api/admin/drivers/<int:driver_id>")
    @role_required("admin")
    def admin_delete_driver(driver_id: int):
        if driver_id == current_user.id:
            return jsonify({"error": "Admin cannot delete themselves"}), 400

        account = db.session.get(Account, driver_id)
        if not account or account.is_deleted:
            return jsonify({"error": "Driver not found"}), 404
        if account.role != "driver":
            return jsonify({"error": "Only driver accounts can be deleted through this endpoint"}), 403

        active_inc = Incident.query.filter(
            Incident.assigned_driver_id == driver_id,
            Incident.status.notin_(ACTIVE_EXCLUSIONS),
        ).first()
        if active_inc:
            return (
                jsonify(
                    {
                        "error": f"Cannot delete driver while assigned to active incident #{active_inc.id} ({active_inc.status})."
                    }
                ),
                409,
            )

        now = utcnow_naive()
        past_count = Incident.query.filter_by(assigned_driver_id=driver_id).count()
        if past_count > 0:
            account.is_deleted = True
            if account.driver_profile:
                account.driver_profile.is_available = False
                account.driver_profile.last_lat = None
                account.driver_profile.last_lng = None
                account.driver_profile.last_seen = None
            DispatchOffer.query.filter_by(driver_id=driver_id, status="pending").update(
                {"status": "expired", "responded_at": now}
            )
            db.session.commit()
            return jsonify(
                {
                    "message": "Driver deactivated (soft-deleted to preserve incident history)",
                    "soft_deleted": True,
                    "driver_id": driver_id,
                }
            )

        DispatchOffer.query.filter_by(driver_id=driver_id).delete()
        db.session.delete(account)
        db.session.commit()
        return jsonify(
            {
                "message": "Driver permanently deleted",
                "soft_deleted": False,
                "driver_id": driver_id,
            }
        )

    @app.get("/api/admin/users/summary")
    @role_required("admin")
    def admin_users_summary():
        try:
            ist_tz = ZoneInfo("Asia/Kolkata")
        except ZoneInfoNotFoundError:
            ist_tz = timezone(timedelta(hours=5, minutes=30))
        now_ist = datetime.now(ist_tz)
        ist_midnight_utc_naive = now_ist.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)

        user_accounts_q = Account.query.filter(Account.role == "user", Account.is_deleted.is_(False))
        total_users = user_accounts_q.count()
        new_users_today = user_accounts_q.filter(Account.created_at >= ist_midnight_utc_naive).count()

        active_requests_now = (
            db.session.query(Incident.user_id)
            .join(Account, Account.id == Incident.user_id)
            .filter(
                Account.role == "user",
                Account.is_deleted.is_(False),
                Incident.status.notin_(ACTIVE_EXCLUSIONS),
            )
            .distinct()
            .count()
        )
        users_ever_sent_sos = (
            db.session.query(Incident.user_id)
            .join(Account, Account.id == Incident.user_id)
            .filter(Account.role == "user", Account.is_deleted.is_(False))
            .distinct()
            .count()
        )
        return jsonify(
            {
                "total_users": total_users,
                "new_users_today": new_users_today,
                "active_requests_now": active_requests_now,
                "users_ever_sent_sos": users_ever_sent_sos,
            }
        )

    @app.get("/api/admin/users")
    @role_required("admin")
    def admin_list_users():
        search = (request.args.get("search") or "").strip()
        try:
            page = max(1, int(request.args.get("page", 1)))
        except ValueError:
            page = 1
        try:
            page_size = min(100, max(1, int(request.args.get("page_size", 20))))
        except ValueError:
            page_size = 20

        q = (
            db.session.query(Account, UserProfile)
            .outerjoin(UserProfile, UserProfile.account_id == Account.id)
            .filter(Account.role == "user", Account.is_deleted.is_(False))
        )
        if search:
            like = f"%{search}%"
            q = q.filter(
                or_(
                    Account.name.ilike(like),
                    Account.username.ilike(like),
                    Account.email.ilike(like),
                    Account.phone.ilike(like),
                )
            )
        total = q.count()
        total_pages = max(1, math.ceil(total / page_size))
        rows = (
            q.order_by(Account.created_at.desc(), Account.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )

        user_ids = [acc.id for acc, _ in rows]
        stats_map: dict[int, dict] = {}
        if user_ids:
            incs = (
                Incident.query.filter(Incident.user_id.in_(user_ids))
                .order_by(Incident.created_at.desc(), Incident.id.desc())
                .all()
            )
            for inc in incs:
                entry = stats_map.setdefault(
                    inc.user_id,
                    {
                        "total_requests": 0,
                        "last_request_at": inc.created_at.isoformat() + "Z",
                        "last_request_status": inc.status,
                        "has_active_request": False,
                    },
                )
                entry["total_requests"] += 1
                if inc.status not in ACTIVE_EXCLUSIONS:
                    entry["has_active_request"] = True

        users = []
        for acc, prof in rows:
            st = stats_map.get(
                acc.id,
                {
                    "total_requests": 0,
                    "last_request_at": None,
                    "last_request_status": None,
                    "has_active_request": False,
                },
            )
            users.append(
                {
                    "id": acc.id,
                    "name": acc.name,
                    "username": acc.username,
                    "email": acc.email,
                    "phone": acc.phone,
                    "age": prof.age if prof else None,
                    "blood_group": prof.blood_group if prof else None,
                    "registered_at": acc.created_at.isoformat() + "Z",
                    **st,
                }
            )

        return jsonify(
            {
                "users": users,
                "pagination": {
                    "page": page,
                    "page_size": page_size,
                    "total": total,
                    "total_pages": total_pages,
                },
            }
        )

    @app.get("/api/admin/users/<int:user_id>")
    @role_required("admin")
    def admin_get_user_detail(user_id: int):
        acc = Account.query.filter_by(id=user_id, role="user", is_deleted=False).first()
        if not acc:
            return jsonify({"error": "User not found"}), 404
        prof = acc.user_profile
        incs = (
            Incident.query.filter_by(user_id=acc.id)
            .order_by(Incident.created_at.desc(), Incident.id.desc())
            .all()
        )
        history = [
            {
                "id": inc.id,
                "status": inc.status,
                "predicted_severity": inc.predicted_severity,
                "dispatch_priority": inc.dispatch_priority,
                "area_label": inc.area_label,
                "emergency_type": inc.emergency_type,
                "user_note": inc.user_note,
                "assigned_driver_name": inc.assigned_driver.name if inc.assigned_driver else None,
                "assigned_driver_vehicle": (
                    inc.assigned_driver.driver_profile.vehicle_number
                    if inc.assigned_driver and inc.assigned_driver.driver_profile
                    else None
                ),
                "created_at": inc.created_at.isoformat() + "Z",
                "assigned_at": inc.assigned_at.isoformat() + "Z" if inc.assigned_at else None,
            }
            for inc in incs
        ]
        return jsonify(
            {
                "user": {
                    "id": acc.id,
                    "name": acc.name,
                    "username": acc.username,
                    "email": acc.email,
                    "phone": acc.phone,
                    "registered_at": acc.created_at.isoformat() + "Z",
                    "age": prof.age if prof else None,
                    "address": prof.address if prof else None,
                    "blood_group": prof.blood_group if prof else None,
                    "allergies": prof.allergies if prof else None,
                    "conditions": prof.conditions if prof else None,
                    "medical_notes": prof.medical_notes if prof else None,
                    "emergency_contact_name": prof.emergency_contact_name if prof else None,
                    "emergency_contact_phone": prof.emergency_contact_phone if prof else None,
                },
                "history": history,
            }
        )

    @app.get("/api/driver/hospitals/options")
    @role_required("driver")
    def driver_hospital_options():
        inc = Incident.query.filter(
            Incident.assigned_driver_id == current_user.id,
            Incident.status.notin_(ACTIVE_EXCLUSIONS),
        ).first()
        if not inc:
            return jsonify({"hospitals": []})
        diverted_ids = {
            n.agency_id
            for n in inc.agency_notifications
            if n.agency_type == "hospital" and n.status == "Diverted"
        }
        return jsonify({"hospitals": get_hospital_candidates(inc, exclude_hospital_ids=diverted_ids)})

    @app.post("/api/driver/incidents/<int:incident_id>/hospital")
    @role_required("driver")
    def driver_select_hospital(incident_id: int):
        inc = db.session.get(Incident, incident_id)
        if not inc:
            return jsonify({"error": "Incident not found"}), 404
        if inc.assigned_driver_id != current_user.id:
            return jsonify({"error": "Forbidden"}), 403
        if inc.status in ACTIVE_EXCLUSIONS:
            return jsonify({"error": "Incident is already closed"}), 400
        data = request.get_json(silent=True) or {}
        try:
            hospital_id = int(data["hospital_id"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"error": "Valid hospital_id is required"}), 400
        hosp = Account.query.filter_by(id=hospital_id, role="hospital", is_deleted=False).first()
        if not hosp or not hosp.agency_profile:
            return jsonify({"error": "Hospital not found"}), 404
        if not hosp.agency_profile.accepting_patients or hosp.agency_profile.available_beds <= 0:
            return jsonify({"error": "Selected hospital has no available beds or is not accepting patients"}), 409
        set_destination_hospital(inc, hosp, actor_role="driver")
        db.session.commit()
        return jsonify({"message": f"Destination hospital set to {hosp.name}", "incident": _serialize_incident_full(inc)})

    @app.get("/api/admin/agencies")
    @role_required("admin")
    def admin_list_agencies():
        rows = (
            db.session.query(Account, AgencyProfile)
            .join(AgencyProfile, AgencyProfile.account_id == Account.id)
            .filter(Account.role.in_(list(VALID_AGENCY_TYPES)), Account.is_deleted.is_(False))
            .order_by(Account.id.desc())
            .all()
        )
        agencies = [
            {
                "id": acc.id,
                "name": acc.name,
                "username": acc.username,
                "email": acc.email,
                "phone": acc.phone,
                "role": acc.role,
                "created_at": acc.created_at.isoformat() + "Z",
                **prof.to_dict(),
            }
            for acc, prof in rows
        ]
        return jsonify({"agencies": agencies})

    @app.post("/api/admin/agencies")
    @role_required("admin")
    def admin_create_agency():
        data = request.get_json(silent=True) or {}
        agency_type = str(data.get("agency_type") or "").strip().lower()
        if agency_type not in VALID_AGENCY_TYPES:
            return jsonify({"error": f"agency_type must be one of {sorted(VALID_AGENCY_TYPES)}"}), 400

        name = str(data.get("name") or "").strip()
        phone = str(data.get("phone") or "").strip()
        identifier = str(data.get("username") or data.get("email") or "").strip().lower()
        address = str(data.get("address") or "").strip()
        password = str(data.get("password") or "")
        if not all([name, phone, identifier, address, password]):
            return jsonify({"error": "name, phone, username, address, and password are required"}), 400
        if len(password) < 6:
            return jsonify({"error": "password must be at least 6 characters"}), 400

        try:
            lat = float(data["lat"])
            lng = float(data["lng"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"error": "Valid numeric lat and lng are required"}), 400
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
            return jsonify({"error": "Coordinates out of range"}), 400

        try:
            radius_km = float(data.get("service_radius_km", 10.0))
        except (TypeError, ValueError):
            return jsonify({"error": "service_radius_km must be numeric"}), 400
        if radius_km <= 0:
            return jsonify({"error": "service_radius_km must be > 0"}), 400

        total_beds = 0
        available_beds = 0
        specs_list = ["general"]
        accepting = True
        if agency_type == "hospital":
            try:
                total_beds = max(0, int(data.get("total_beds", 0)))
                available_beds = max(0, int(data.get("available_beds", total_beds)))
            except (TypeError, ValueError):
                return jsonify({"error": "Bed counts must be integers"}), 400
            raw_specs = data.get("specialties") or ["general"]
            if isinstance(raw_specs, str):
                raw_specs = [s.strip().lower() for s in raw_specs.split(",") if s.strip()]
            specs_list = [str(s).strip().lower() for s in raw_specs if str(s).strip().lower() in VALID_SPECIALTIES]
            if not specs_list:
                specs_list = ["general"]
            accepting = bool(data.get("accepting_patients", True))

        existing = Account.query.filter(or_(Account.username == identifier, Account.email == identifier)).first()
        if existing:
            return jsonify({"error": "An account with this username/email already exists"}), 409

        acc = Account(
            username=identifier,
            email=identifier,
            phone=phone,
            name=name,
            role=agency_type,
        )
        acc.set_password(password)
        db.session.add(acc)
        db.session.flush()
        prof = AgencyProfile(
            account_id=acc.id,
            agency_type=agency_type,
            address=address,
            lat=lat,
            lng=lng,
            service_radius_km=radius_km,
            total_beds=total_beds,
            available_beds=available_beds,
            specialties=json.dumps(specs_list),
            accepting_patients=accepting,
        )
        db.session.add(prof)
        db.session.commit()
        return jsonify({
            "message": f"{agency_type.title()} account created",
            "agency": {
                "id": acc.id,
                "name": acc.name,
                "username": acc.username,
                "email": acc.email,
                "phone": acc.phone,
                "role": acc.role,
                **prof.to_dict(),
            },
        }), 201

    @app.patch("/api/admin/agencies/<int:agency_id>")
    @role_required("admin")
    def admin_update_agency(agency_id: int):
        acc = Account.query.filter(
            Account.id == agency_id,
            Account.role.in_(list(VALID_AGENCY_TYPES)),
            Account.is_deleted.is_(False),
        ).first()
        if not acc or not acc.agency_profile:
            return jsonify({"error": "Agency not found"}), 404
        prof = acc.agency_profile
        data = request.get_json(silent=True) or {}

        for field in ("name", "phone"):
            if field in data:
                val = str(data[field] or "").strip()
                if not val:
                    return jsonify({"error": f"{field} cannot be empty"}), 400
                setattr(acc, field, val)
        if "address" in data:
            addr = str(data["address"] or "").strip()
            if not addr:
                return jsonify({"error": "address cannot be empty"}), 400
            prof.address = addr
        if "lat" in data and "lng" in data:
            try:
                lat, lng = float(data["lat"]), float(data["lng"])
            except (TypeError, ValueError):
                return jsonify({"error": "Valid lat and lng required"}), 400
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
                return jsonify({"error": "Coordinates out of range"}), 400
            prof.lat, prof.lng = lat, lng
        if "service_radius_km" in data:
            try:
                r = float(data["service_radius_km"])
                if r <= 0:
                    raise ValueError
                prof.service_radius_km = r
            except (TypeError, ValueError):
                return jsonify({"error": "service_radius_km must be positive"}), 400
        if acc.role == "hospital":
            if "total_beds" in data:
                prof.total_beds = max(0, int(data["total_beds"]))
            if "available_beds" in data:
                prof.available_beds = max(0, int(data["available_beds"]))
            if "accepting_patients" in data:
                prof.accepting_patients = bool(data["accepting_patients"])
            if "specialties" in data:
                raw_specs = data["specialties"] or ["general"]
                specs_list = [str(s).strip().lower() for s in raw_specs if str(s).strip().lower() in VALID_SPECIALTIES]
                prof.specialties = json.dumps(specs_list or ["general"])
        if data.get("password"):
            pw = str(data["password"])
            if len(pw) < 6:
                return jsonify({"error": "password must be at least 6 characters"}), 400
            acc.set_password(pw)

        db.session.commit()
        return jsonify({"message": "Agency updated", "agency": {"id": acc.id, "name": acc.name, "phone": acc.phone, "role": acc.role, **prof.to_dict()}})

    @app.delete("/api/admin/agencies/<int:agency_id>")
    @role_required("admin")
    def admin_delete_agency(agency_id: int):
        acc = Account.query.filter(
            Account.id == agency_id,
            Account.role.in_(list(VALID_AGENCY_TYPES)),
            Account.is_deleted.is_(False),
        ).first()
        if not acc:
            return jsonify({"error": "Agency not found"}), 404

        has_history = (
            AgencyNotification.query.filter_by(agency_id=agency_id).count() > 0
            or Incident.query.filter_by(destination_hospital_id=agency_id).count() > 0
        )
        if has_history:
            acc.is_deleted = True
            db.session.commit()
            return jsonify({"message": "Agency deactivated (history preserved)", "soft_deleted": True})
        db.session.delete(acc)
        db.session.commit()
        return jsonify({"message": "Agency deleted", "soft_deleted": False})

    @app.post("/api/admin/incidents/<int:incident_id>/notify-agency")
    @role_required("admin")
    def admin_notify_agency(incident_id: int):
        inc = db.session.get(Incident, incident_id)
        if not inc:
            return jsonify({"error": "Incident not found"}), 404
        data = request.get_json(silent=True) or {}
        try:
            agency_id = int(data["agency_id"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"error": "Valid agency_id required"}), 400
        ag = Account.query.filter(
            Account.id == agency_id, Account.role.in_(list(VALID_AGENCY_TYPES)), Account.is_deleted.is_(False)
        ).first()
        if not ag or not ag.agency_profile:
            return jsonify({"error": "Agency not found"}), 404
        if ag.role == "hospital":
            set_destination_hospital(inc, ag, actor_role="admin")
        else:
            from backend.dispatch import haversine_km
            dist = round(haversine_km(inc.lat, inc.lng, ag.agency_profile.lat, ag.agency_profile.lng), 3)
            existing = AgencyNotification.query.filter_by(incident_id=inc.id, agency_id=ag.id).first()
            now = utcnow_naive()
            if not existing:
                db.session.add(AgencyNotification(
                    incident_id=inc.id, agency_id=ag.id, agency_type=ag.role,
                    distance_km=dist, status="Notified", is_destination=False, created_at=now, updated_at=now
                ))
                db.session.add(IncidentEvent(
                    incident_id=inc.id, status=f"{ag.role.title()} Notified", actor_role="admin",
                    note=f"Admin notified {ag.name} ({dist:.2f} km)", created_at=now
                ))
        db.session.commit()
        return jsonify({"message": f"Notified {ag.name}", "incident": _serialize_incident_full(inc)})

    @app.post("/api/admin/incidents/<int:incident_id>/hospital")
    @role_required("admin")
    def admin_override_hospital(incident_id: int):
        inc = db.session.get(Incident, incident_id)
        if not inc:
            return jsonify({"error": "Incident not found"}), 404
        data = request.get_json(silent=True) or {}
        try:
            hospital_id = int(data["hospital_id"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"error": "Valid hospital_id required"}), 400
        hosp = Account.query.filter_by(id=hospital_id, role="hospital", is_deleted=False).first()
        if not hosp or not hosp.agency_profile:
            return jsonify({"error": "Hospital not found"}), 404
        set_destination_hospital(inc, hosp, actor_role="admin")
        db.session.commit()
        return jsonify({"message": f"Hospital updated to {hosp.name}", "incident": _serialize_incident_full(inc)})

    @app.get("/api/hospital/dashboard")
    @role_required("hospital")
    def hospital_dashboard():
        prof = current_user.agency_profile
        if not prof:
            return jsonify({"error": "Hospital profile missing"}), 404
        active_incs = (
            Incident.query.filter(
                Incident.destination_hospital_id == current_user.id,
                Incident.status.notin_(ACTIVE_EXCLUSIONS),
            )
            .order_by(Incident.updated_at.desc())
            .all()
        )
        incoming = []
        for inc in active_incs:
            notif = AgencyNotification.query.filter_by(
                incident_id=inc.id, agency_id=current_user.id
            ).first()
            if notif and notif.status != "Diverted":
                incoming.append(serialize_incident_for_hospital(inc, notif, current_user.id, log_access=True))
        if incoming:
            db.session.commit()
        return jsonify({"hospital": {"id": current_user.id, "name": current_user.name, "phone": current_user.phone, **prof.to_dict()}, "incoming": incoming})

    @app.patch("/api/hospital/profile")
    @role_required("hospital")
    def hospital_update_profile():
        prof = current_user.agency_profile
        if not prof:
            return jsonify({"error": "Hospital profile missing"}), 404
        data = request.get_json(silent=True) or {}
        if "available_beds" in data:
            try:
                prof.available_beds = max(0, int(data["available_beds"]))
            except (TypeError, ValueError):
                return jsonify({"error": "available_beds must be an integer"}), 400
        if "accepting_patients" in data:
            prof.accepting_patients = bool(data["accepting_patients"])
        if "specialties" in data:
            raw_specs = data["specialties"] or ["general"]
            specs_list = [str(s).strip().lower() for s in raw_specs if str(s).strip().lower() in VALID_SPECIALTIES]
            prof.specialties = json.dumps(specs_list or ["general"])
        db.session.commit()
        return jsonify({"message": "Hospital capacity updated", "hospital": {"id": current_user.id, "name": current_user.name, **prof.to_dict()}})

    @app.post("/api/hospital/incidents/<int:incident_id>/status")
    @role_required("hospital")
    def hospital_update_incident_status(incident_id: int):
        inc = db.session.get(Incident, incident_id)
        if not inc:
            return jsonify({"error": "Incident not found"}), 404
        if inc.destination_hospital_id != current_user.id:
            return jsonify({"error": "Forbidden"}), 403
        data = request.get_json(silent=True) or {}
        new_status = str(data.get("status") or "").strip()
        if new_status not in HOSPITAL_TRANSITIONS:
            return jsonify({"error": f"status must be one of {sorted(HOSPITAL_TRANSITIONS)}"}), 400

        now = utcnow_naive()
        notif = AgencyNotification.query.filter_by(incident_id=inc.id, agency_id=current_user.id).first()
        if notif:
            notif.status = new_status
            notif.updated_at = now
        inc.updated_at = now

        if new_status == "Diverted":
            if notif:
                notif.is_destination = False
            inc.hospital_status = "Diverted"
            db.session.add(IncidentEvent(
                incident_id=inc.id,
                status="Hospital Diverted",
                actor_role="hospital",
                note=f"{current_user.name} cannot accept; finding next hospital",
                created_at=now,
            ))
            rec = recommend_destination_hospital(inc, exclude_hospital_ids={current_user.id}, actor_role="system")
            db.session.commit()
            return jsonify({
                "message": "Diverted and re-routed" if rec else "Diverted; no alternative hospital available",
                "reassigned_hospital": rec.agency.name if rec and rec.agency else None,
            })

        inc.hospital_status = new_status
        db.session.add(IncidentEvent(
            incident_id=inc.id,
            status=f"Hospital {new_status}",
            actor_role="hospital",
            note=f"{current_user.name}: {new_status}",
            created_at=now,
        ))
        db.session.commit()
        return jsonify({"message": f"Hospital status updated to {new_status}"})

    @app.get("/api/agency/incidents")
    @role_required("police", "fire")
    def agency_list_incidents():
        notifs = (
            AgencyNotification.query.join(Incident, Incident.id == AgencyNotification.incident_id)
            .filter(
                AgencyNotification.agency_id == current_user.id,
                Incident.status.notin_(ACTIVE_EXCLUSIONS),
            )
            .order_by(AgencyNotification.created_at.desc())
            .all()
        )
        items = [serialize_incident_for_police_fire(n.incident, n) for n in notifs]
        return jsonify({"incidents": items, "agency_type": current_user.role, "agency_name": current_user.name})

    @app.patch("/api/agency/incidents/<int:incident_id>/status")
    @role_required("police", "fire")
    def agency_update_status(incident_id: int):
        notif = AgencyNotification.query.filter_by(incident_id=incident_id, agency_id=current_user.id).first()
        if not notif:
            return jsonify({"error": "Incident notification not found for this agency"}), 404
        data = request.get_json(silent=True) or {}
        new_status = str(data.get("status") or "").strip()
        if new_status not in POLICE_FIRE_TRANSITIONS:
            return jsonify({"error": f"status must be one of {sorted(POLICE_FIRE_TRANSITIONS)}"}), 400
        now = utcnow_naive()
        notif.status = new_status
        notif.updated_at = now
        notif.incident.updated_at = now
        db.session.add(IncidentEvent(
            incident_id=incident_id,
            status=f"{current_user.role.title()} {new_status}",
            actor_role=current_user.role,
            note=f"{current_user.name}: {new_status}",
            created_at=now,
        ))
        db.session.commit()
        return jsonify({"message": f"Status updated to {new_status}", "incident": serialize_incident_for_police_fire(notif.incident, notif)})

    @app.get("/api/admin/ml-insights")
    @role_required("admin")
    def admin_ml_insights_api():
        comp_path = RESULTS_DIR / "model_comparison.csv"
        meta_path = MODELS_DIR / "model_metadata.json"
        analysis_path = RESULTS_DIR / "ANALYSIS.md"

        models_rows = []
        if comp_path.exists():
            with comp_path.open("r", encoding="utf-8", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    parsed = {}
                    for k, v in row.items():
                        if k == "model":
                            parsed[k] = v
                        else:
                            try:
                                parsed[k] = float(v)
                            except (TypeError, ValueError):
                                parsed[k] = v
                    models_rows.append(parsed)

        metadata = {}
        if meta_path.exists():
            metadata = json.loads(meta_path.read_text(encoding="utf-8"))

        analysis_md = analysis_path.read_text(encoding="utf-8") if analysis_path.exists() else ""
        charts = sorted(p.name for p in RESULTS_DIR.glob("*.png")) if RESULTS_DIR.exists() else []

        return jsonify(
            {
                "models": models_rows,
                "metadata": metadata,
                "analysis_markdown": analysis_md,
                "charts": charts,
            }
        )

    @app.get("/api/incidents/<int:incident_id>")
    @login_required
    def get_incident_detail(incident_id: int):
        process_pending_escalations()
        incident = db.session.get(Incident, incident_id)
        if not incident:
            return jsonify({"error": "Incident not found"}), 404

        if current_user.role == "admin":
            return jsonify({"incident": _serialize_incident_full(incident)})
        if current_user.role == "driver":
            if incident.assigned_driver_id != current_user.id:
                return (
                    jsonify(
                        {
                            "error": "Forbidden",
                            "message": "Victim medical details are only visible to the assigned driver or admin.",
                        }
                    ),
                    403,
                )
            return jsonify({"incident": _serialize_incident_full(incident)})
        if current_user.role == "user":
            if incident.user_id != current_user.id:
                return jsonify({"error": "Forbidden"}), 403
            return jsonify({"incident": _serialize_incident_for_user(incident)})

        return jsonify({"error": "Forbidden"}), 403

    @app.patch("/api/incidents/<int:incident_id>/status")
    @role_required("driver", "admin")
    def update_incident_status(incident_id: int):
        incident = db.session.get(Incident, incident_id)
        if not incident:
            return jsonify({"error": "Incident not found"}), 404

        if current_user.role == "driver" and incident.assigned_driver_id != current_user.id:
            return (
                jsonify({"error": "Forbidden", "message": "Only the assigned driver or admin can update status."}),
                403,
            )

        data = request.get_json(silent=True) or {}
        new_status = str(data.get("status") or "").strip()
        if new_status not in DRIVER_TRANSITIONS:
            return jsonify({"error": f"status must be one of {DRIVER_TRANSITIONS}"}), 400
        if incident.status in ACTIVE_EXCLUSIONS:
            return jsonify({"error": f"Cannot update incident in {incident.status} state"}), 400

        incident.status = new_status
        incident.updated_at = utcnow_naive()
        if new_status == "Closed" and incident.assigned_driver and incident.assigned_driver.driver_profile:
            incident.assigned_driver.driver_profile.is_available = True
        db.session.add(
            IncidentEvent(
                incident_id=incident.id,
                status=new_status,
                actor_role=current_user.role,
                note=f"Status updated to {new_status}",
            )
        )

        db.session.commit()
        return jsonify({"message": "Status updated", "incident": _serialize_incident_full(incident)})

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
