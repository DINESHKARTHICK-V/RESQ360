"""SQLAlchemy database models for RESQ360."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from backend.extensions import db


def utcnow_naive() -> datetime:
    """Return current UTC timestamp without tzinfo for consistent SQLite comparisons."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Account(UserMixin, db.Model):
    __tablename__ = "accounts"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(120), unique=True, nullable=False, index=True)
    email = db.Column(db.String(120), unique=True, nullable=True)
    phone = db.Column(db.String(32), nullable=True)
    name = db.Column(db.String(120), nullable=False)
    role = db.Column(db.String(20), nullable=False, index=True)  # user, driver, admin, hospital, police, fire
    password_hash = db.Column(db.String(256), nullable=False)
    is_deleted = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow_naive, nullable=False)

    user_profile = db.relationship(
        "UserProfile", back_populates="account", uselist=False, cascade="all, delete-orphan"
    )
    driver_profile = db.relationship(
        "DriverProfile", back_populates="account", uselist=False, cascade="all, delete-orphan"
    )
    agency_profile = db.relationship(
        "AgencyProfile", back_populates="account", uselist=False, cascade="all, delete-orphan"
    )

    def set_password(self, raw_password: str) -> None:
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password: str) -> bool:
        return check_password_hash(self.password_hash, raw_password)

    def to_basic_dict(self) -> dict:
        data = {
            "id": self.id,
            "username": self.username,
            "email": self.email,
            "phone": self.phone,
            "name": self.name,
            "role": self.role,
        }
        if self.role == "user" and self.user_profile:
            data["profile"] = self.user_profile.to_dict()
        elif self.role == "driver" and self.driver_profile:
            data["driver"] = self.driver_profile.to_dict()
        elif self.role in ("hospital", "police", "fire") and self.agency_profile:
            data["agency"] = self.agency_profile.to_dict()
        return data


class UserProfile(db.Model):
    __tablename__ = "user_profiles"

    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(db.Integer, db.ForeignKey("accounts.id"), unique=True, nullable=False)
    age = db.Column(db.Integer, nullable=False)
    address = db.Column(db.String(255), nullable=False)
    blood_group = db.Column(db.String(10), nullable=False)
    emergency_contact_name = db.Column(db.String(120), nullable=False)
    emergency_contact_phone = db.Column(db.String(32), nullable=False)
    medical_notes = db.Column(db.Text, nullable=True)
    allergies = db.Column(db.Text, nullable=True)
    conditions = db.Column(db.Text, nullable=True)

    account = db.relationship("Account", back_populates="user_profile")

    def to_dict(self) -> dict:
        return {
            "age": self.age,
            "address": self.address,
            "blood_group": self.blood_group,
            "emergency_contact_name": self.emergency_contact_name,
            "emergency_contact_phone": self.emergency_contact_phone,
            "medical_notes": self.medical_notes,
            "allergies": self.allergies,
            "conditions": self.conditions,
        }


class DriverProfile(db.Model):
    __tablename__ = "driver_profiles"

    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(db.Integer, db.ForeignKey("accounts.id"), unique=True, nullable=False)
    vehicle_number = db.Column(db.String(40), nullable=False)
    vehicle_type = db.Column(db.String(40), nullable=True)
    is_available = db.Column(db.Boolean, default=True, nullable=False)
    last_lat = db.Column(db.Float, nullable=True)
    last_lng = db.Column(db.Float, nullable=True)
    last_seen = db.Column(db.DateTime, nullable=True)

    account = db.relationship("Account", back_populates="driver_profile")

    def to_dict(self) -> dict:
        return {
            "vehicle_number": self.vehicle_number,
            "vehicle_type": self.vehicle_type,
            "is_available": self.is_available,
            "last_lat": self.last_lat,
            "last_lng": self.last_lng,
            "last_seen": self.last_seen.isoformat() + "Z" if self.last_seen else None,
        }


class Incident(db.Model):
    __tablename__ = "incidents"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("accounts.id"), nullable=False, index=True)
    assigned_driver_id = db.Column(db.Integer, db.ForeignKey("accounts.id"), nullable=True, index=True)

    lat = db.Column(db.Float, nullable=False)
    lng = db.Column(db.Float, nullable=False)
    accuracy = db.Column(db.Float, nullable=True)
    area_label = db.Column(db.String(120), nullable=False)

    status = db.Column(db.String(40), default="Reported", nullable=False, index=True)
    predicted_severity = db.Column(db.Integer, nullable=False)
    severity_probabilities = db.Column(db.Text, nullable=False)  # JSON string
    dispatch_priority = db.Column(db.String(40), nullable=False)
    recommended_agencies = db.Column(db.Text, nullable=False)  # JSON string
    weather_source = db.Column(db.String(32), nullable=False)
    weather_snapshot = db.Column(db.Text, nullable=False)  # JSON string

    current_wave = db.Column(db.Integer, default=1, nullable=False)
    last_offer_wave_at = db.Column(db.DateTime, nullable=True)
    emergency_type = db.Column(db.String(40), nullable=True)
    user_note = db.Column(db.Text, nullable=True)
    destination_hospital_id = db.Column(db.Integer, db.ForeignKey("accounts.id"), nullable=True, index=True)
    hospital_status = db.Column(db.String(30), nullable=True)
    assigned_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow_naive, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False)

    reporter = db.relationship("Account", foreign_keys=[user_id])
    assigned_driver = db.relationship("Account", foreign_keys=[assigned_driver_id])
    destination_hospital = db.relationship("Account", foreign_keys=[destination_hospital_id])
    offers = db.relationship("DispatchOffer", back_populates="incident", cascade="all, delete-orphan")
    agency_notifications = db.relationship(
        "AgencyNotification", back_populates="incident", cascade="all, delete-orphan"
    )
    events = db.relationship(
        "IncidentEvent",
        back_populates="incident",
        cascade="all, delete-orphan",
        order_by="IncidentEvent.created_at.asc()",
    )


class IncidentEvent(db.Model):
    __tablename__ = "incident_events"

    id = db.Column(db.Integer, primary_key=True)
    incident_id = db.Column(db.Integer, db.ForeignKey("incidents.id"), nullable=False, index=True)
    status = db.Column(db.String(60), nullable=False)
    actor_role = db.Column(db.String(20), nullable=False)
    note = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow_naive, nullable=False)

    incident = db.relationship("Incident", back_populates="events")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "actor_role": self.actor_role,
            "note": self.note,
            "created_at": self.created_at.isoformat() + "Z",
        }


class DispatchOffer(db.Model):
    __tablename__ = "dispatch_offers"

    id = db.Column(db.Integer, primary_key=True)
    incident_id = db.Column(db.Integer, db.ForeignKey("incidents.id"), nullable=False, index=True)
    driver_id = db.Column(db.Integer, db.ForeignKey("accounts.id"), nullable=False, index=True)
    distance_km = db.Column(db.Float, nullable=False)
    wave = db.Column(db.Integer, default=1, nullable=False)
    status = db.Column(db.String(20), default="pending", nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow_naive, nullable=False)
    expires_at = db.Column(db.DateTime, nullable=True)
    responded_at = db.Column(db.DateTime, nullable=True)

    incident = db.relationship("Incident", back_populates="offers")
    driver = db.relationship("Account", foreign_keys=[driver_id])


class AgencyProfile(db.Model):
    __tablename__ = "agency_profiles"

    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(db.Integer, db.ForeignKey("accounts.id"), unique=True, nullable=False)
    agency_type = db.Column(db.String(20), nullable=False, index=True)  # hospital, police, fire
    address = db.Column(db.String(255), nullable=False)
    lat = db.Column(db.Float, nullable=False)
    lng = db.Column(db.Float, nullable=False)
    service_radius_km = db.Column(db.Float, default=10.0, nullable=False)
    total_beds = db.Column(db.Integer, default=0, nullable=False)
    available_beds = db.Column(db.Integer, default=0, nullable=False)
    specialties = db.Column(db.Text, default='["general"]', nullable=False)
    accepting_patients = db.Column(db.Boolean, default=True, nullable=False)

    account = db.relationship("Account", back_populates="agency_profile")

    def get_specialties(self) -> list[str]:
        try:
            vals = json.loads(self.specialties or "[]")
            return [str(v).strip().lower() for v in vals if str(v).strip()]
        except Exception:
            return ["general"]

    def to_dict(self) -> dict:
        return {
            "agency_type": self.agency_type,
            "address": self.address,
            "lat": self.lat,
            "lng": self.lng,
            "service_radius_km": self.service_radius_km,
            "total_beds": self.total_beds,
            "available_beds": self.available_beds,
            "specialties": self.get_specialties(),
            "accepting_patients": self.accepting_patients,
        }


class AgencyNotification(db.Model):
    __tablename__ = "agency_notifications"

    id = db.Column(db.Integer, primary_key=True)
    incident_id = db.Column(db.Integer, db.ForeignKey("incidents.id"), nullable=False, index=True)
    agency_id = db.Column(db.Integer, db.ForeignKey("accounts.id"), nullable=False, index=True)
    agency_type = db.Column(db.String(20), nullable=False, index=True)
    distance_km = db.Column(db.Float, nullable=True)
    status = db.Column(db.String(30), default="Notified", nullable=False)
    is_destination = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow_naive, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False)

    incident = db.relationship("Incident", back_populates="agency_notifications")
    agency = db.relationship("Account", foreign_keys=[agency_id])


class AgencyAccessLog(db.Model):
    __tablename__ = "agency_access_logs"

    id = db.Column(db.Integer, primary_key=True)
    incident_id = db.Column(db.Integer, db.ForeignKey("incidents.id"), nullable=False, index=True)
    agency_id = db.Column(db.Integer, db.ForeignKey("accounts.id"), nullable=False, index=True)
    accessed_at = db.Column(db.DateTime, default=utcnow_naive, nullable=False)
