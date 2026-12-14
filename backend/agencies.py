"""Multi-agency notification rules, hospital recommendation, and privacy-scoped serialization."""

from __future__ import annotations

from backend.dispatch import haversine_km
from backend.extensions import db
from backend.models import (
    Account,
    AgencyAccessLog,
    AgencyNotification,
    AgencyProfile,
    Incident,
    IncidentEvent,
    utcnow_naive,
)

# Single easy-to-edit notification configuration
AGENCY_NOTIFICATION_RULES: dict[str | None, list[str]] = {
    "Accident": ["police", "hospital"],
    "Fire": ["fire", "hospital"],
    "Medical": ["hospital"],
    "Other": ["hospital"],
    None: ["hospital"],
}

EMERGENCY_SPECIALTY_MAP: dict[str | None, str] = {
    "Fire": "burns",
    "Accident": "trauma",
    "Medical": "cardiac",
}

VALID_AGENCY_TYPES = {"hospital", "police", "fire"}
VALID_SPECIALTIES = {"general", "cardiac", "trauma", "burns", "pediatric", "maternity"}
POLICE_FIRE_TRANSITIONS = {"Acknowledged", "On the way", "Cleared"}
HOSPITAL_TRANSITIONS = {"Acknowledged", "Ready", "Diverted"}


def _notify_nearest_field_agency(incident: Incident, agency_type: str) -> AgencyNotification | None:
    """Alert the nearest active police/fire agency if incident is within its service radius."""
    existing = AgencyNotification.query.filter_by(
        incident_id=incident.id, agency_type=agency_type
    ).first()
    if existing:
        return existing

    candidates = (
        db.session.query(Account, AgencyProfile)
        .join(AgencyProfile, AgencyProfile.account_id == Account.id)
        .filter(
            Account.role == agency_type,
            Account.is_deleted.is_(False),
            AgencyProfile.agency_type == agency_type,
        )
        .all()
    )
    in_range: list[tuple[float, int, Account]] = []
    for acc, prof in candidates:
        dist = haversine_km(incident.lat, incident.lng, prof.lat, prof.lng)
        radius = prof.service_radius_km if prof.service_radius_km is not None else 10.0
        if dist <= radius:
            in_range.append((round(dist, 3), acc.id, acc))

    if not in_range:
        return None

    in_range.sort(key=lambda item: (item[0], item[1]))
    best_dist, _aid, best_acc = in_range[0]
    now = utcnow_naive()
    notif = AgencyNotification(
        incident_id=incident.id,
        agency_id=best_acc.id,
        agency_type=agency_type,
        distance_km=best_dist,
        status="Notified",
        is_destination=False,
        created_at=now,
        updated_at=now,
    )
    db.session.add(notif)
    db.session.add(
        IncidentEvent(
            incident_id=incident.id,
            status=f"{agency_type.title()} Notified",
            actor_role="system",
            note=f"Notified {best_acc.name} ({best_dist:.2f} km)",
            created_at=now,
        )
    )
    return notif


def get_hospital_candidates(incident: Incident, exclude_hospital_ids: set[int] | None = None) -> list[dict]:
    """Return accepting hospitals with available_beds > 0 sorted by specialty match then distance."""
    excluded = set(exclude_hospital_ids or set())
    preferred_spec = EMERGENCY_SPECIALTY_MAP.get(incident.emergency_type)

    rows = (
        db.session.query(Account, AgencyProfile)
        .join(AgencyProfile, AgencyProfile.account_id == Account.id)
        .filter(
            Account.role == "hospital",
            Account.is_deleted.is_(False),
            AgencyProfile.agency_type == "hospital",
            AgencyProfile.accepting_patients.is_(True),
            AgencyProfile.available_beds > 0,
        )
        .all()
    )

    scored: list[tuple[int, float, int, dict]] = []
    for acc, prof in rows:
        if acc.id in excluded:
            continue
        specs = prof.get_specialties()
        dist = round(haversine_km(incident.lat, incident.lng, prof.lat, prof.lng), 3)
        if preferred_spec and preferred_spec in specs:
            tier = 0
        elif "general" in specs:
            tier = 1
        else:
            tier = 2
        scored.append(
            (
                tier,
                dist,
                acc.id,
                {
                    "id": acc.id,
                    "name": acc.name,
                    "phone": acc.phone,
                    "address": prof.address,
                    "lat": prof.lat,
                    "lng": prof.lng,
                    "distance_km": dist,
                    "available_beds": prof.available_beds,
                    "total_beds": prof.total_beds,
                    "specialties": specs,
                    "specialty_match": bool(preferred_spec and preferred_spec in specs),
                },
            )
        )

    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in scored]


def set_destination_hospital(
    incident: Incident,
    hospital_acc: Account,
    distance_km: float | None = None,
    actor_role: str = "system",
) -> AgencyNotification:
    """Assign destination hospital on incident and create/activate its notification."""
    now = utcnow_naive()
    prof = hospital_acc.agency_profile
    if distance_km is None and prof:
        distance_km = round(haversine_km(incident.lat, incident.lng, prof.lat, prof.lng), 3)

    for n in incident.agency_notifications:
        if n.agency_type == "hospital" and n.is_destination and n.agency_id != hospital_acc.id:
            n.is_destination = False
            n.updated_at = now

    notif = AgencyNotification.query.filter_by(
        incident_id=incident.id, agency_id=hospital_acc.id
    ).first()
    if not notif:
        notif = AgencyNotification(
            incident_id=incident.id,
            agency_id=hospital_acc.id,
            agency_type="hospital",
            distance_km=distance_km,
            status="Notified",
            is_destination=True,
            created_at=now,
            updated_at=now,
        )
        db.session.add(notif)
    else:
        notif.status = "Notified"
        notif.is_destination = True
        notif.distance_km = distance_km
        notif.updated_at = now

    incident.destination_hospital_id = hospital_acc.id
    incident.hospital_status = "Notified"
    incident.updated_at = now
    db.session.add(
        IncidentEvent(
            incident_id=incident.id,
            status="Hospital Notified",
            actor_role=actor_role,
            note=f"Destination hospital set to {hospital_acc.name}" + (f" ({distance_km:.2f} km)" if distance_km is not None else ""),
            created_at=now,
        )
    )
    return notif


def recommend_destination_hospital(
    incident: Incident,
    exclude_hospital_ids: set[int] | None = None,
    actor_role: str = "system",
) -> AgencyNotification | None:
    """Recommend nearest eligible hospital and attach it as destination on the incident."""
    diverted_ids = {
        n.agency_id
        for n in incident.agency_notifications
        if n.agency_type == "hospital" and n.status == "Diverted"
    }
    excluded = set(exclude_hospital_ids or set()) | diverted_ids
    candidates = get_hospital_candidates(incident, exclude_hospital_ids=excluded)
    if not candidates:
        incident.destination_hospital_id = None
        incident.hospital_status = None
        return None
    best = candidates[0]
    hospital_acc = db.session.get(Account, best["id"])
    if not hospital_acc:
        return None
    return set_destination_hospital(incident, hospital_acc, distance_km=best["distance_km"], actor_role=actor_role)


def notify_agencies_for_incident(incident: Incident) -> None:
    """Non-blocking agency notification based on AGENCY_NOTIFICATION_RULES."""
    required_types = AGENCY_NOTIFICATION_RULES.get(incident.emergency_type, ["hospital"])
    for ag_type in required_types:
        if ag_type in ("police", "fire"):
            _notify_nearest_field_agency(incident, ag_type)
        elif ag_type == "hospital" and incident.assigned_driver_id and not incident.destination_hospital_id:
            recommend_destination_hospital(incident)


def build_user_agency_chips(incident: Incident) -> list[str]:
    """Return short non-sensitive agency status chips for the user tracking view."""
    chips: list[str] = []
    for n in incident.agency_notifications:
        if n.agency_type == "police":
            if n.status == "Cleared":
                chips.append("Police cleared")
            elif n.status == "On the way":
                chips.append("Police on the way")
            elif n.status == "Acknowledged":
                chips.append("Police acknowledged")
            else:
                chips.append("Police notified")
        elif n.agency_type == "fire":
            if n.status == "Cleared":
                chips.append("Fire cleared")
            elif n.status == "On the way":
                chips.append("Fire crew on the way")
            elif n.status == "Acknowledged":
                chips.append("Fire acknowledged")
            else:
                chips.append("Fire notified")
        elif n.agency_type == "hospital" and n.is_destination:
            if n.status == "Ready":
                chips.append("Hospital ready")
            elif n.status == "Acknowledged":
                chips.append("Hospital preparing")
            elif n.status != "Diverted":
                chips.append("Hospital notified")
    # Deduplicate preserving order
    return list(dict.fromkeys(chips))


def serialize_incident_for_police_fire(inc: Incident, notif: AgencyNotification) -> dict:
    """Strict non-medical serialization for police and fire dashboards."""
    return {
        "id": inc.id,
        "incident_status": inc.status,
        "agency_status": notif.status,
        "emergency_type": inc.emergency_type or "Unspecified",
        "lat": inc.lat,
        "lng": inc.lng,
        "area_label": inc.area_label,
        "dispatch_priority": inc.dispatch_priority,
        "predicted_severity": inc.predicted_severity,
        "distance_km": notif.distance_km,
        "created_at": inc.created_at.isoformat() + "Z",
        "notified_at": notif.created_at.isoformat() + "Z",
        "updated_at": notif.updated_at.isoformat() + "Z",
    }


def serialize_incident_for_hospital(
    inc: Incident,
    notif: AgencyNotification,
    hospital_id: int,
    log_access: bool = True,
) -> dict:
    """Serialize incoming patient summary ONLY for the chosen destination hospital and log access."""
    if log_access:
        db.session.add(
            AgencyAccessLog(
                incident_id=inc.id,
                agency_id=hospital_id,
                accessed_at=utcnow_naive(),
            )
        )

    eta_min = None
    hosp_acc = db.session.get(Account, hospital_id)
    h_prof = hosp_acc.agency_profile if hosp_acc else None
    if h_prof and inc.assigned_driver and inc.assigned_driver.driver_profile:
        dp = inc.assigned_driver.driver_profile
        if dp.last_lat is not None and dp.last_lng is not None:
            to_inc = haversine_km(dp.last_lat, dp.last_lng, inc.lat, inc.lng)
            to_hosp = haversine_km(inc.lat, inc.lng, h_prof.lat, h_prof.lng)
            eta_min = max(1, round(((to_inc + to_hosp) / 35.0) * 60))
    if eta_min is None and notif.distance_km is not None:
        eta_min = max(1, round((notif.distance_km / 35.0) * 60))

    prof = inc.reporter.user_profile if inc.reporter else None
    driver = inc.assigned_driver
    drv_prof = driver.driver_profile if driver else None

    return {
        "id": inc.id,
        "incident_status": inc.status,
        "hospital_status": notif.status,
        "emergency_type": inc.emergency_type or "Unspecified",
        "eta_min": eta_min,
        "distance_km": notif.distance_km,
        "patient_age": prof.age if prof else None,
        "blood_group": prof.blood_group if prof else None,
        "medical_notes": prof.medical_notes if prof else None,
        "allergies": prof.allergies if prof else None,
        "conditions": prof.conditions if prof else None,
        "driver_name": driver.name if driver else None,
        "driver_vehicle": drv_prof.vehicle_number if drv_prof else None,
        "created_at": inc.created_at.isoformat() + "Z",
        "assigned_at": inc.assigned_at.isoformat() + "Z" if inc.assigned_at else None,
    }
