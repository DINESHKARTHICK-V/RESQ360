"""Sequential nearest-first dispatch logic with background worker and atomic SQLite locking."""

from __future__ import annotations

import math
import os
import threading
from datetime import timedelta

from sqlalchemy import exists, or_, select, update

from backend.extensions import db
from backend.models import Account, DispatchOffer, DriverProfile, Incident, IncidentEvent, utcnow_naive

# Configurable dispatch constants (single source of truth)
RECENT_LOCATION_SECONDS = int(os.environ.get("RESQ360_HEARTBEAT_SECONDS", "30"))
OFFER_TIMEOUT_SECONDS = int(os.environ.get("RESQ360_OFFER_TIMEOUT_SECONDS", "20"))
RETRY_ROUND_SECONDS = int(os.environ.get("RESQ360_RETRY_ROUND_SECONDS", "20"))
DECLINE_COOLDOWN_SECONDS = int(os.environ.get("RESQ360_DECLINE_COOLDOWN_SECONDS", "120"))
MAX_DISPATCH_WAIT_SECONDS = int(os.environ.get("RESQ360_MAX_DISPATCH_WAIT_SECONDS", "300"))
MAX_DISPATCH_RADIUS_KM = float(os.environ.get("RESQ360_MAX_DISPATCH_RADIUS_KM", "20"))

ACTIVE_INCIDENT_EXCLUSIONS = ("Closed", "Cancelled")

_DISPATCH_LOCK = threading.Lock()
_WORKER_STARTED = False
_WORKER_STOP = threading.Event()


def get_offer_timeout_seconds() -> int:
    return int(os.environ.get("RESQ360_OFFER_TIMEOUT_SECONDS", str(OFFER_TIMEOUT_SECONDS)))


def get_retry_round_seconds() -> int:
    return int(os.environ.get("RESQ360_RETRY_ROUND_SECONDS", str(RETRY_ROUND_SECONDS)))


def get_decline_cooldown_seconds() -> int:
    return int(os.environ.get("RESQ360_DECLINE_COOLDOWN_SECONDS", str(DECLINE_COOLDOWN_SECONDS)))


def get_max_dispatch_wait_seconds() -> int:
    return int(os.environ.get("RESQ360_MAX_DISPATCH_WAIT_SECONDS", str(MAX_DISPATCH_WAIT_SECONDS)))


def get_max_dispatch_radius_km() -> float:
    return float(os.environ.get("RESQ360_MAX_DISPATCH_RADIUS_KM", str(MAX_DISPATCH_RADIUS_KM)))


def get_busy_driver_ids() -> set[int]:
    """Return IDs of drivers currently assigned to an active (not Closed/Cancelled) incident."""
    rows = (
        db.session.query(Incident.assigned_driver_id)
        .filter(
            Incident.assigned_driver_id.isnot(None),
            ~Incident.status.in_(ACTIVE_INCIDENT_EXCLUSIONS),
        )
        .all()
    )
    return {row[0] for row in rows if row[0] is not None}


def get_reserved_driver_ids() -> set[int]:
    """Return IDs of drivers currently holding an active pending offer on any open incident."""
    rows = (
        db.session.query(DispatchOffer.driver_id)
        .join(Incident, Incident.id == DispatchOffer.incident_id)
        .filter(
            DispatchOffer.status == "pending",
            Incident.status == "Reported",
            Incident.assigned_driver_id.is_(None),
        )
        .all()
    )
    return {row[0] for row in rows if row[0] is not None}


def is_driver_online(profile: DriverProfile | None, now=None) -> bool:
    """Shared online rule: is_available is True AND last_seen is within RECENT_LOCATION_SECONDS (30s)."""
    if not profile or not profile.is_available or not profile.last_seen:
        return False
    ref_now = now or utcnow_naive()
    return (ref_now - profile.last_seen).total_seconds() <= RECENT_LOCATION_SECONDS


def get_driver_status(
    account: Account,
    profile: DriverProfile | None,
    busy_ids: set[int] | None = None,
    now=None,
) -> str:
    """Return canonical driver status badge: 'Busy', 'Online', or 'Offline'."""
    if busy_ids is None:
        busy_ids = get_busy_driver_ids()
    if account.id in busy_ids:
        return "Busy"
    if is_driver_online(profile, now=now):
        return "Online"
    return "Offline"


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in kilometers."""
    r = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def _find_nearest_eligible_driver(
    incident: Incident,
    round_num: int,
    busy_ids: set[int],
    reserved_ids: set[int],
    now=None,
) -> tuple[Account, float] | None:
    """Find the single nearest eligible online driver for this incident and round."""
    ref_now = now or utcnow_naive()
    cutoff = ref_now - timedelta(seconds=RECENT_LOCATION_SECONDS)
    decline_cutoff = ref_now - timedelta(seconds=get_decline_cooldown_seconds())
    max_radius = get_max_dispatch_radius_km()

    offered_this_round = {
        row[0]
        for row in db.session.query(DispatchOffer.driver_id)
        .filter(
            DispatchOffer.incident_id == incident.id,
            DispatchOffer.wave == round_num,
        )
        .all()
    }
    recently_declined = {
        row[0]
        for row in db.session.query(DispatchOffer.driver_id)
        .filter(
            DispatchOffer.incident_id == incident.id,
            DispatchOffer.status == "declined",
            DispatchOffer.responded_at.isnot(None),
            DispatchOffer.responded_at >= decline_cutoff,
        )
        .all()
    }

    candidates = (
        db.session.query(Account, DriverProfile)
        .join(DriverProfile, DriverProfile.account_id == Account.id)
        .filter(
            Account.role == "driver",
            Account.is_deleted.is_(False),
            DriverProfile.is_available.is_(True),
            DriverProfile.last_lat.isnot(None),
            DriverProfile.last_lng.isnot(None),
            DriverProfile.last_seen.isnot(None),
            DriverProfile.last_seen >= cutoff,
        )
        .all()
    )

    scored: list[tuple[float, int, Account]] = []
    for account, profile in candidates:
        if (
            account.id in busy_ids
            or account.id in reserved_ids
            or account.id in offered_this_round
            or account.id in recently_declined
        ):
            continue
        dist = haversine_km(incident.lat, incident.lng, profile.last_lat, profile.last_lng)
        if dist <= max_radius:
            scored.append((round(dist, 3), account.id, account))

    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1]))
    best_dist, _id, best_acc = scored[0]
    return best_acc, best_dist


def _issue_single_offer(incident: Incident, driver_acc: Account, dist_km: float, round_num: int, now) -> DispatchOffer:
    timeout_sec = get_offer_timeout_seconds()
    offer = DispatchOffer(
        incident_id=incident.id,
        driver_id=driver_acc.id,
        distance_km=dist_km,
        wave=round_num,
        status="pending",
        created_at=now,
        expires_at=now + timedelta(seconds=timeout_sec),
    )
    db.session.add(offer)
    incident.current_wave = round_num
    incident.last_offer_wave_at = now
    incident.updated_at = now
    return offer


def create_offer_wave(incident: Incident, wave: int = 1) -> list[DispatchOffer]:
    """Issue the first sequential nearest-driver offer for a new incident (or leave Searching)."""
    with _DISPATCH_LOCK:
        now = utcnow_naive()
        busy_ids = get_busy_driver_ids()
        reserved_ids = get_reserved_driver_ids()
        match = _find_nearest_eligible_driver(incident, wave, busy_ids, reserved_ids, now=now)
        incident.current_wave = wave
        incident.last_offer_wave_at = now
        incident.updated_at = now
        if not match:
            return []
        driver_acc, dist_km = match
        offer = _issue_single_offer(incident, driver_acc, dist_km, wave, now)
        return [offer]


def process_dispatch_tick() -> None:
    """
    Idempotent sequential dispatch step:
    - Escalate incidents waiting >= MAX_DISPATCH_WAIT_SECONDS to 'Unassigned - needs admin'.
    - Expire timed-out pending offers, or skip pending offers whose driver went offline/busy.
    - For open incidents without a pending offer, offer to the next nearest eligible driver,
      or start a new round every RETRY_ROUND_SECONDS if candidates ran out.
    """
    with _DISPATCH_LOCK:
        now = utcnow_naive()
        timeout_sec = get_offer_timeout_seconds()
        retry_sec = get_retry_round_seconds()
        max_wait_sec = get_max_dispatch_wait_seconds()

        open_incidents = (
            Incident.query.filter(
                Incident.status == "Reported",
                Incident.assigned_driver_id.is_(None),
            )
            .order_by(Incident.created_at.asc())
            .all()
        )
        if not open_incidents:
            return

        busy_ids = get_busy_driver_ids()
        reserved_ids = get_reserved_driver_ids()
        dirty = False

        for inc in open_incidents:
            elapsed = (now - inc.created_at).total_seconds()
            pending_offers = [o for o in inc.offers if o.status == "pending"]

            # 1. Total search timeout (default 5 minutes) -> Unassigned - needs admin
            if elapsed >= max_wait_sec:
                for po in pending_offers:
                    po.status = "expired"
                    po.responded_at = now
                    reserved_ids.discard(po.driver_id)
                inc.status = "Unassigned - needs admin"
                inc.updated_at = now
                db.session.add(
                    IncidentEvent(
                        incident_id=inc.id,
                        status="Unassigned - needs admin",
                        actor_role="system",
                        note="No driver accepted within search timeout; escalated to control room.",
                        created_at=now,
                    )
                )
                dirty = True
                continue

            # 2. Check existing pending offer(s)
            active_pending = None
            for po in pending_offers:
                exp = po.expires_at or (po.created_at + timedelta(seconds=timeout_sec))
                if now >= exp:
                    po.status = "expired"
                    po.responded_at = now
                    reserved_ids.discard(po.driver_id)
                    dirty = True
                else:
                    drv = po.driver
                    prof = drv.driver_profile if drv else None
                    if not drv or drv.is_deleted or po.driver_id in busy_ids or not is_driver_online(prof, now=now):
                        po.status = "skipped"
                        po.responded_at = now
                        reserved_ids.discard(po.driver_id)
                        dirty = True
                    else:
                        active_pending = po

            if active_pending is not None:
                continue

            # 3. No active pending offer -> find next nearest eligible driver in current round
            match = _find_nearest_eligible_driver(inc, inc.current_wave, busy_ids, reserved_ids, now=now)
            if match:
                driver_acc, dist_km = match
                _issue_single_offer(inc, driver_acc, dist_km, inc.current_wave, now)
                reserved_ids.add(driver_acc.id)
                dirty = True
                continue

            # 4. Candidates exhausted in current round -> retry next round every RETRY_ROUND_SECONDS
            last_at = inc.last_offer_wave_at or inc.created_at
            if (now - last_at).total_seconds() >= retry_sec:
                next_round = inc.current_wave + 1
                inc.current_wave = next_round
                inc.last_offer_wave_at = now
                inc.updated_at = now
                dirty = True
                match2 = _find_nearest_eligible_driver(inc, next_round, busy_ids, reserved_ids, now=now)
                if match2:
                    driver_acc, dist_km = match2
                    _issue_single_offer(inc, driver_acc, dist_km, next_round, now)
                    reserved_ids.add(driver_acc.id)

        if dirty:
            db.session.commit()


def process_pending_escalations() -> None:
    """Backward-compatible entry point invoked on polls."""
    process_dispatch_tick()


def start_dispatch_worker(app) -> None:
    """Start the 1-second background dispatch worker thread once (guarded against Flask reloader)."""
    global _WORKER_STARTED
    if _WORKER_STARTED or app.config.get("TESTING"):
        return
    if app.debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return

    _WORKER_STARTED = True

    def _loop() -> None:
        while not _WORKER_STOP.is_set():
            try:
                with app.app_context():
                    process_dispatch_tick()
            except Exception:
                try:
                    db.session.rollback()
                except Exception:
                    pass
            _WORKER_STOP.wait(1.0)

    t = threading.Thread(target=_loop, name="resq360-dispatch-worker", daemon=True)
    t.start()


def accept_offer_atomic(incident_id: int, driver_id: int) -> tuple[bool, str, int]:
    """
    Atomically assign an incident to the winning driver.
    Rejects expired offers or already-assigned incidents with 409.
    """
    db.session.commit()
    now = utcnow_naive()

    pending_offer_exists = exists(
        select(DispatchOffer.id).where(
            DispatchOffer.incident_id == incident_id,
            DispatchOffer.driver_id == driver_id,
            DispatchOffer.status == "pending",
            or_(DispatchOffer.expires_at.is_(None), DispatchOffer.expires_at > now),
        )
    )
    driver_available_exists = exists(
        select(DriverProfile.id).where(
            DriverProfile.account_id == driver_id,
            DriverProfile.is_available.is_(True),
        )
    )

    result = db.session.execute(
        update(Incident)
        .where(
            Incident.id == incident_id,
            Incident.assigned_driver_id.is_(None),
            Incident.status.in_(["Reported", "Unassigned - needs admin"]),
            pending_offer_exists,
            driver_available_exists,
        )
        .values(
            assigned_driver_id=driver_id,
            status="Assigned",
            assigned_at=now,
            updated_at=now,
        )
    )

    if result.rowcount == 1:
        db.session.execute(
            update(DriverProfile)
            .where(DriverProfile.account_id == driver_id)
            .values(is_available=False)
        )
        db.session.execute(
            update(DispatchOffer)
            .where(
                DispatchOffer.incident_id == incident_id,
                DispatchOffer.driver_id == driver_id,
                DispatchOffer.status == "pending",
            )
            .values(status="accepted", responded_at=now)
        )
        db.session.execute(
            update(DispatchOffer)
            .where(
                DispatchOffer.incident_id == incident_id,
                DispatchOffer.driver_id != driver_id,
                DispatchOffer.status == "pending",
            )
            .values(status="expired", responded_at=now)
        )
        db.session.add(
            IncidentEvent(
                incident_id=incident_id,
                status="Assigned",
                actor_role="driver",
                note=f"Accepted by driver #{driver_id}",
                created_at=now,
            )
        )
        db.session.commit()
        return True, "Incident assigned to driver", 200

    db.session.rollback()

    incident = db.session.get(Incident, incident_id)
    if not incident:
        return False, "Incident not found", 404
    if incident.assigned_driver_id is not None:
        return False, "Incident was already claimed by another driver", 409

    driver_profile = DriverProfile.query.filter_by(account_id=driver_id).first()
    if not driver_profile or not driver_profile.is_available:
        return False, "Driver is currently marked busy/unavailable", 409

    offer = (
        DispatchOffer.query.filter_by(incident_id=incident_id, driver_id=driver_id)
        .order_by(DispatchOffer.created_at.desc())
        .first()
    )
    if not offer:
        return False, "No dispatch offer exists for this driver", 404
    if offer.status == "pending" and offer.expires_at and now >= offer.expires_at:
        return False, "Offer has expired", 409
    if offer.status != "pending":
        return False, f"Offer is no longer pending (status: {offer.status})", 409

    return False, "Incident could not be assigned", 409
