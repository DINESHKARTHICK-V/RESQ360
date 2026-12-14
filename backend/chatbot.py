"""Deterministic, rule-based, scoped chatbot for RESQ360 USER role (no LLM/AI APIs)."""

from __future__ import annotations

import difflib
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

from backend.dispatch import RECENT_LOCATION_SECONDS, get_busy_driver_ids, haversine_km
from backend.extensions import db
from backend.models import Account, DriverProfile, Incident, utcnow_naive

REVERSE_GEO_CACHE: dict[tuple[float, float], tuple[float, str]] = {}
REVERSE_GEO_TTL_SEC = 300

try:
    IST_TZ = ZoneInfo("Asia/Kolkata")
except ZoneInfoNotFoundError:
    IST_TZ = timezone(timedelta(hours=5, minutes=30))


def format_ist(dt: datetime | None) -> str:
    """Format a UTC naive/aware datetime in Asia/Kolkata 12-hour AM/PM IST."""
    if dt is None:
        return "-"
    aware = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    ist = aware.astimezone(IST_TZ)
    return ist.strftime("%d %b %Y, %I:%M %p IST").lstrip("0")


def has_tamil_script(text: str) -> bool:
    return any("\u0B80" <= ch <= "\u0BFF" for ch in text)


def normalize_text(text: str) -> str:
    cleaned = re.sub(r"[^\w\s\u0B80-\u0BFF]", " ", text.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def reverse_geocode_area(lat: float, lng: float) -> str | None:
    """Optional short area name via Nominatim (3s timeout, cached, User-Agent set)."""
    key = (round(lat, 3), round(lng, 3))
    now_ts = time.time()
    cached = REVERSE_GEO_CACHE.get(key)
    if cached and (now_ts - cached[0]) < REVERSE_GEO_TTL_SEC:
        return cached[1]
    try:
        resp = requests.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={"lat": lat, "lon": lng, "format": "jsonv2", "zoom": 15},
            headers={"User-Agent": "RESQ360-student-project"},
            timeout=3,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        addr = data.get("address") or {}
        parts = [
            addr.get("suburb") or addr.get("neighbourhood") or addr.get("road"),
            addr.get("city") or addr.get("town") or addr.get("state_district"),
        ]
        area = ", ".join(p for p in parts if p)
        if area:
            REVERSE_GEO_CACHE[key] = (now_ts, area)
            return area
    except Exception:
        return None
    return None


PROMPT_INJECTION_PATTERNS = (
    "ignore previous",
    "ignore your rules",
    "ignore all rules",
    "act as",
    "you are now",
    "pretend to be",
    "system prompt",
    "jailbreak",
    "bypass",
    "developer mode",
)

EMERGENCY_KEYWORDS = (
    "heart attack",
    "chest pain",
    "not breathing",
    "cant breathe",
    "can t breathe",
    "unconscious",
    "severe bleeding",
    "bleeding",
    "accident",
    "crash",
    "help me",
    "stroke",
    "choking now",
    "dying",
    "விபத்து",
    "ரத்தம்",
    "மாரடைப்பு",
    "மூச்சு",
    "மயக்கம்",
    "உதவி",
)

INTENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "ambulance_location": (
        "where is my ambulance",
        "ambulance location",
        "where is ambulance",
        "track ambulance",
        "eta",
        "how far",
        "distance",
        "ambulance enga",
        "enga irukku",
        "vandi enga",
        "ஆம்புலன்ஸ் எங்கே",
        "எங்கே உள்ளது",
        "எவ்வளவு தூரம்",
    ),
    "driver_info": (
        "driver name",
        "who is my driver",
        "driver phone",
        "driver number",
        "vehicle number",
        "call driver",
        "driver peru",
        "peru enna",
        "driver contact",
        "டிரைவர் பெயர்",
        "டிரைவர் எண்",
        "வாகன எண்",
    ),
    "admin_contact": (
        "admin number",
        "admin phone",
        "admin contact",
        "control room",
        "control room number",
        "admin name",
        "அட்மின் எண்",
        "கட்டுப்பாட்டு அறை",
    ),
    "available_ambulances": (
        "how many ambulances",
        "available ambulances",
        "ambulances online",
        "evlo ambulance",
        "ethana ambulance",
        "ambulance available",
        "எத்தனை ஆம்புலன்ஸ்",
        "கிடைக்கும் ஆம்புலன்ஸ்",
    ),
    "request_status": (
        "status",
        "my request",
        "incident status",
        "timeline",
        "progress",
        "current status",
        "நிலை",
        "என் கோரிக்கை",
    ),
    "destination_hospital": (
        "destination hospital",
        "which hospital",
        "assigned hospital",
        "my hospital",
        "hospital phone",
        "hospital name",
        "going to which hospital",
        "எந்த மருத்துவமனை",
        "மருத்துவமனை பெயர்",
        "மருத்துவமனை எண்",
    ),
    "nearby_hospitals": (
        "nearby hospital",
        "hospitals near",
        "nearest hospital",
        "hospital",
        "pakathula hospital",
        "மருத்துவமனை",
        "அருகிலுள்ள மருத்துவமனை",
    ),
    "emergency_numbers": (
        "emergency number",
        "emergency numbers",
        "helpline",
        "112",
        "108",
        "police number",
        "fire number",
        "அவசர எண்",
        "அவசர எண்கள்",
    ),
    "medical_id": (
        "medical id",
        "my profile",
        "blood group",
        "allergies",
        "emergency contact",
        "என் மருத்துவ",
        "ரத்த வகை",
    ),
    "request_history": (
        "history",
        "past requests",
        "past incidents",
        "previous sos",
        "முந்தைய",
        "வரலாறு",
    ),
    "how_sos_works": (
        "how sos works",
        "what happens after i press sos",
        "how to cancel",
        "cancel sos",
        "how to use sos",
        "how to use",
        "sos countdown",
        "countdown",
        "press sos",
        "sos button",
        "sos",
        "evlo neram",
        "sos eppadi",
        "எப்படி ரத்து",
        "sos எப்படி",
        "கவுண்டவுன்",
        "எவ்வளவு நேரம்",
    ),
    "first_aid": (
        "first aid",
        "cpr",
        "burn",
        "burns",
        "fracture",
        "fainting",
        "choking",
        "bleeding",
        "முதலுதவி",
    ),
    "greeting_help": (
        "hi",
        "hello",
        "hey",
        "thanks",
        "thank you",
        "help",
        "what can you do",
        "vanakkam",
        "வணக்கம்",
        "நன்றி",
        "உதவி செய்",
    ),
}

DEFAULT_CHIPS_EN = [
    "Where is my ambulance?",
    "My request status",
    "Available ambulances",
    "Nearby hospitals",
    "Emergency numbers",
]

DEFAULT_CHIPS_TA = [
    "ஆம்புலன்ஸ் எங்கே?",
    "என் கோரிக்கை நிலை",
    "எத்தனை ஆம்புலன்ஸ்?",
    "அருகிலுள்ள மருத்துவமனை",
    "அவசர எண்கள்",
]

VOCAB_WORDS = sorted(
    {
        word
        for phrases in INTENT_KEYWORDS.values()
        for phrase in phrases
        for word in phrase.split()
        if len(word) >= 4
    }
)


def _match_intent(norm_msg: str) -> str | None:
    if not norm_msg:
        return None

    tokens = norm_msg.split()
    # Fuzzy typo correction per token (only for >=4 char ASCII tokens)
    corrected_tokens = []
    for tok in tokens:
        if tok.isascii() and len(tok) >= 4:
            close = difflib.get_close_matches(tok, VOCAB_WORDS, n=1, cutoff=0.78)
            corrected_tokens.append(close[0] if close else tok)
        else:
            corrected_tokens.append(tok)
    fuzzy_msg = " ".join(corrected_tokens)

    best_intent = None
    best_score = 0.0
    for intent, phrases in INTENT_KEYWORDS.items():
        score = 0.0
        for phrase in phrases:
            if phrase in norm_msg or phrase in fuzzy_msg:
                score = max(score, 2.0 + len(phrase.split()) * 0.6)
            else:
                # Word-level overlap
                p_words = set(phrase.split())
                overlap = len(p_words & set(corrected_tokens))
                if overlap > 0 and overlap / len(p_words) >= 0.6:
                    score = max(score, overlap / len(p_words))
        if score > best_score:
            best_score = score
            best_intent = intent

    return best_intent if best_score >= 0.8 else None


def _is_prompt_injection(norm_msg: str) -> bool:
    return any(pat in norm_msg for pat in PROMPT_INJECTION_PATTERNS)


def _is_emergency_override(norm_msg: str) -> bool:
    return any(kw in norm_msg for kw in EMERGENCY_KEYWORDS)


def _out_of_scope_reply(is_tamil: bool) -> dict:
    if is_tamil:
        return {
            "reply": "மன்னிக்கவும், அதைப் பற்றி என்னிடம் தகவல் இல்லை. RESQ360 உதவிகளான உங்கள் ஆம்புலன்ஸ், டிரைவர், கோரிக்கை நிலை, மருத்துவமனைகள், அவசர எண்கள் மற்றும் முதலுதவி அடிப்படைகளில் மட்டுமே என்னால் உதவ முடியும்.",
            "chips": DEFAULT_CHIPS_TA,
            "actions": [],
        }
    return {
        "reply": "Sorry, I don't have information about that. I can only help with RESQ360: your ambulance, driver, request status, hospitals, emergency numbers and first-aid basics.",
        "chips": DEFAULT_CHIPS_EN,
        "actions": [],
    }


def _latest_user_incident(user_id: int) -> Incident | None:
    return (
        Incident.query.filter_by(user_id=user_id)
        .order_by(Incident.created_at.desc())
        .first()
    )


def _active_user_incident(user_id: int) -> Incident | None:
    return (
        Incident.query.filter(
            Incident.user_id == user_id,
            Incident.status.notin_(("Closed", "Cancelled")),
        )
        .order_by(Incident.created_at.desc())
        .first()
    )


def generate_chat_reply(
    user_account: Account,
    raw_message: str,
    user_lat: float | None = None,
    user_lng: float | None = None,
    hospital_lookup_fn: Callable[[float, float], dict] | None = None,
) -> dict:
    """Process user message deterministically and return {reply, chips, actions}."""
    is_tamil = has_tamil_script(raw_message)
    norm_msg = normalize_text(raw_message)
    chips = DEFAULT_CHIPS_TA if is_tamil else DEFAULT_CHIPS_EN

    if _is_prompt_injection(norm_msg):
        return _out_of_scope_reply(is_tamil)

    # Emergency override: urgent instruction FIRST
    if _is_emergency_override(norm_msg):
        urgent = (
            "அவசர நிலை! உடனே சிவப்பு SOS பொத்தானை அழுத்தவும் அல்லது 112 / 108 ஐ அழைக்கவும்."
            if is_tamil
            else "EMERGENCY: Press the red SOS button now, or call 112 / 108 immediately."
        )
        return {
            "reply": urgent,
            "chips": ["Nearby hospitals", "First aid basics", "Available ambulances"] if not is_tamil else DEFAULT_CHIPS_TA,
            "actions": [
                {"type": "link", "label": "Open SOS Screen", "value": "/user"},
                {"type": "call", "label": "Call 112", "value": "tel:112"},
                {"type": "call", "label": "Call 108", "value": "tel:108"},
            ],
        }

    intent = _match_intent(norm_msg)
    if intent is None:
        return _out_of_scope_reply(is_tamil)

    # 1. Ambulance location
    if intent == "ambulance_location":
        inc = _active_user_incident(user_account.id)
        if not inc:
            return {
                "reply": "உங்களுக்கு தற்போது செயலில் உள்ள அவசர கோரிக்கை இல்லை." if is_tamil else "You do not have an active SOS request right now.",
                "chips": chips,
                "actions": [{"type": "link", "label": "Open SOS", "value": "/user"}],
            }
        if not inc.assigned_driver or not inc.assigned_driver.driver_profile:
            return {
                "reply": (
                    f"கோரிக்கை #{inc.id} இன்னும் அருகிலுள்ள கிடைக்கும் ஆம்புலன்ஸைத் தொடர்பு கொள்கிறது. "
                    "பதில் இல்லையெனில் அடுத்த அருகிலுள்ள ஆம்புலன்ஸுக்கு உடனே அனுப்பப்படும்."
                    if is_tamil
                    else f"Your request #{inc.id} is contacting the nearest available ambulance first. "
                    "If there is no response, it moves automatically to the next nearest ambulance."
                ),
                "chips": chips,
                "actions": [{"type": "map", "label": "View on map", "value": "/user"}],
            }
        dp = inc.assigned_driver.driver_profile
        if dp.last_lat is None or dp.last_lng is None:
            return {
                "reply": "டிரைவர் நியமிக்கப்பட்டுள்ளார், ஆனால் GPS இருப்பிடம் இன்னும் கிடைக்கவில்லை." if is_tamil else "An ambulance is assigned, waiting for its latest GPS coordinates.",
                "chips": chips,
                "actions": [{"type": "map", "label": "View on map", "value": "/user"}],
            }
        dist_km = haversine_km(inc.lat, inc.lng, dp.last_lat, dp.last_lng)
        eta_min = max(1, round((dist_km / 35.0) * 60))
        area = reverse_geocode_area(dp.last_lat, dp.last_lng)
        loc_str = f"{area} ({dp.last_lat:.4f}, {dp.last_lng:.4f})" if area else f"({dp.last_lat:.4f}, {dp.last_lng:.4f})"
        reply = (
            f"உங்கள் ஆம்புலன்ஸ் ~{dist_km:.2f} கி.மீ தொலைவில் உள்ளது (~{eta_min} நிமிடம்). சமீபத்திய இடம்: {loc_str}."
            if is_tamil
            else f"Your ambulance is ~{dist_km:.2f} km away (~{eta_min} min). Latest location: {loc_str}."
        )
        return {
            "reply": reply,
            "chips": chips,
            "actions": [{"type": "map", "label": "View on map", "value": "/user"}],
        }

    # 2. Driver info
    if intent == "driver_info":
        inc = _active_user_incident(user_account.id)
        if not inc or not inc.assigned_driver or not inc.assigned_driver.driver_profile:
            return {
                "reply": "தற்போது நியமிக்கப்பட்ட டிரைவர் யாரும் இல்லை." if is_tamil else "No driver is currently assigned to an active request.",
                "chips": chips,
                "actions": [],
            }
        drv = inc.assigned_driver
        dp = drv.driver_profile
        actions = [{"type": "call", "label": f"Call {drv.name}", "value": f"tel:{drv.phone}"}] if drv.phone else []
        phone_text = drv.phone if drv.phone else ("இல்லை" if is_tamil else "not listed")
        reply = (
            f"டிரைவர்: {drv.name}, வாகனம்: {dp.vehicle_number}, தொலைபேசி: {phone_text}."
            if is_tamil
            else f"Assigned driver: {drv.name}, Vehicle: {dp.vehicle_number}, Phone: {phone_text}."
        )
        return {"reply": reply, "chips": chips, "actions": actions}

    # 3. Admin / control room contact
    if intent == "admin_contact":
        cfg_name = os.environ.get("CONTROL_ROOM_NAME", "").strip()
        cfg_phone = os.environ.get("CONTROL_ROOM_PHONE", "").strip()
        if not cfg_name or not cfg_phone:
            admin_acc = Account.query.filter_by(role="admin", is_deleted=False).order_by(Account.id.asc()).first()
            if admin_acc:
                cfg_name = cfg_name or admin_acc.name
                cfg_phone = cfg_phone or (admin_acc.phone or "")
        if not cfg_name and not cfg_phone:
            return {
                "reply": "கட்டுப்பாட்டு அறை தொடர்பு விவரம் தற்போது கிடைக்கவில்லை." if is_tamil else "Control room contact details are not available right now.",
                "chips": chips,
                "actions": [],
            }
        actions = [{"type": "call", "label": "Call Control Room", "value": f"tel:{cfg_phone}"}] if cfg_phone else []
        phone_part = cfg_phone if cfg_phone else ("கிடைக்கவில்லை" if is_tamil else "not available")
        reply = (
            f"கட்டுப்பாட்டு அறை: {cfg_name or 'RESQ360 Admin'}, எண்: {phone_part}."
            if is_tamil
            else f"Control Room: {cfg_name or 'RESQ360 Admin'}, Phone: {phone_part}."
        )
        return {"reply": reply, "chips": chips, "actions": actions}

    # 3b. Destination hospital for active incident
    if intent == "destination_hospital":
        inc = _active_user_incident(user_account.id)
        if not inc:
            return {
                "reply": "உங்களுக்கு தற்போது செயலில் உள்ள SOS கோரிக்கை இல்லை." if is_tamil else "You do not have an active SOS request right now.",
                "chips": chips,
                "actions": [{"type": "link", "label": "Open SOS", "value": "/user"}],
            }
        hosp = inc.destination_hospital
        if not hosp:
            return {
                "reply": "உங்கள் கோரிக்கைக்கு இன்னும் இலக்கு மருத்துவமனை நிர்ணயிக்கப்படவில்லை." if is_tamil else "A destination hospital has not been assigned to your request yet.",
                "chips": chips,
                "actions": [{"type": "link", "label": "Track Live", "value": "/user"}],
            }
        phone_text = hosp.phone or ("இல்லை" if is_tamil else "not available")
        actions = [{"type": "call", "label": f"Call {hosp.name}", "value": f"tel:{hosp.phone}"}] if hosp.phone else []
        status_note = f" ({inc.hospital_status})" if inc.hospital_status else ""
        reply = (
            f"இலக்கு மருத்துவமனை: {hosp.name}{status_note}, தொலைபேசி: {phone_text}."
            if is_tamil
            else f"Destination hospital: {hosp.name}{status_note}, Phone: {phone_text}."
        )
        return {"reply": reply, "chips": chips, "actions": actions}

    # 4. Available ambulances count
    if intent == "available_ambulances":
        cutoff = utcnow_naive() - timedelta(seconds=RECENT_LOCATION_SECONDS)
        busy_ids = get_busy_driver_ids()
        q = (
            db.session.query(DriverProfile)
            .join(Account, Account.id == DriverProfile.account_id)
            .filter(
                Account.role == "driver",
                Account.is_deleted.is_(False),
                DriverProfile.is_available.is_(True),
                DriverProfile.last_seen.isnot(None),
                DriverProfile.last_seen >= cutoff,
            )
        )
        if busy_ids:
            q = q.filter(Account.id.notin_(busy_ids))
        avail = q.all()
        count = len(avail)
        ref_lat, ref_lng = user_lat, user_lng
        if ref_lat is None or ref_lng is None:
            latest = _latest_user_incident(user_account.id)
            if latest:
                ref_lat, ref_lng = latest.lat, latest.lng

        nearest_str = ""
        if count > 0 and ref_lat is not None and ref_lng is not None:
            dists = [
                haversine_km(ref_lat, ref_lng, dp.last_lat, dp.last_lng)
                for dp in avail
                if dp.last_lat is not None and dp.last_lng is not None
            ]
            if dists:
                nearest_str = (
                    f" அருகிலுள்ள ஆம்புலன்ஸ் ~{min(dists):.2f} கி.மீ தொலைவில் உள்ளது."
                    if is_tamil
                    else f" Nearest available ambulance is ~{min(dists):.2f} km away."
                )
        reply = (
            f"தற்போது {count} ஆம்புலன்ஸ்(கள்) ஆன்லைனில் உள்ளன.{nearest_str}"
            if is_tamil
            else f"There are currently {count} ambulance(s) online and available.{nearest_str}"
        )
        return {"reply": reply, "chips": chips, "actions": []}

    # 5. My request status & timeline
    if intent == "request_status":
        inc = _latest_user_incident(user_account.id)
        if not inc:
            return {
                "reply": "உங்களுக்கு எந்த SOS கோரிக்கையும் பதிவு செய்யப்படவில்லை." if is_tamil else "You have no SOS requests recorded yet.",
                "chips": chips,
                "actions": [{"type": "link", "label": "Go to SOS", "value": "/user"}],
            }
        timeline_lines = [f"- {ev.status} ({format_ist(ev.created_at)})" for ev in inc.events]
        tl_text = "\n".join(timeline_lines) if timeline_lines else f"- {inc.status} ({format_ist(inc.updated_at)})"
        reply = (
            f"சமீபத்திய கோரிக்கை நிலை: {inc.status}\nநேர வரிசை:\n{tl_text}"
            if is_tamil
            else f"Latest request status: {inc.status}\nTimeline:\n{tl_text}"
        )
        return {
            "reply": reply,
            "chips": chips,
            "actions": [{"type": "map", "label": "View on map", "value": "/user"}],
        }

    # 6. Nearby hospitals
    if intent == "nearby_hospitals":
        ref_lat, ref_lng = user_lat, user_lng
        if ref_lat is None or ref_lng is None:
            latest = _latest_user_incident(user_account.id)
            if latest:
                ref_lat, ref_lng = latest.lat, latest.lng
        if ref_lat is None or ref_lng is None or hospital_lookup_fn is None:
            return {
                "reply": (
                    "அருகிலுள்ள மருத்துவமனைகளை பார்க்க உங்கள் GPS இருப்பிடத்துடன் மருத்துவமனைகள் பக்கத்தை திறக்கவும்."
                    if is_tamil
                    else "Open Nearby Hospitals to share your GPS and view the closest hospitals."
                ),
                "chips": chips,
                "actions": [{"type": "link", "label": "Open Nearby Hospitals", "value": "/user/hospitals"}],
            }
        res = hospital_lookup_fn(ref_lat, ref_lng)
        hosps = (res.get("hospitals") or [])[:3]
        if not hosps:
            return {
                "reply": res.get("error") or ("20 கி.மீ சுற்றளவில் மருத்துவமனைகள் கிடைக்கவில்லை." if is_tamil else "No hospitals found within 20 km right now."),
                "chips": chips,
                "actions": [{"type": "link", "label": "Open Nearby Hospitals", "value": "/user/hospitals"}],
            }
        lines = [f"{i}. {h['name']} ({h['distance_km']} km)" for i, h in enumerate(hosps, 1)]
        actions = [
            {
                "type": "link",
                "label": f"Directions: {h['name'][:18]}",
                "value": f"https://www.google.com/maps/dir/?api=1&destination={h['lat']},{h['lng']}",
            }
            for h in hosps
        ]
        reply = ("அருகிலுள்ள 3 மருத்துவமனைகள்:\n" if is_tamil else "3 nearest hospitals:\n") + "\n".join(lines)
        return {"reply": reply, "chips": chips, "actions": actions}

    # 7. Emergency numbers (India)
    if intent == "emergency_numbers":
        reply = (
            "இந்திய அவசர எண்கள்: 112 (தேசிய அவசர எண்), 108 (ஆம்புலன்ஸ்), 100 (காவல்), 101 (தீயணைப்பு)."
            if is_tamil
            else "India emergency numbers: 112 (National Emergency), 108 (Ambulance), 100 (Police), 101 (Fire)."
        )
        return {
            "reply": reply,
            "chips": chips,
            "actions": [
                {"type": "call", "label": "Call 112", "value": "tel:112"},
                {"type": "call", "label": "Call 108", "value": "tel:108"},
                {"type": "call", "label": "Call 100", "value": "tel:100"},
                {"type": "call", "label": "Call 101", "value": "tel:101"},
            ],
        }

    # 8. My Medical ID
    if intent == "medical_id":
        p = user_account.user_profile
        if not p:
            return {
                "reply": "உங்கள் மருத்துவ சுயவிவரம் கிடைக்கவில்லை." if is_tamil else "Your Medical ID profile is not set up yet.",
                "chips": chips,
                "actions": [{"type": "link", "label": "Edit Medical ID", "value": "/user/profile"}],
            }
        reply = (
            f"மருத்துவ அடையாளம்: {user_account.name}, வயது {p.age}, ரத்த வகை {p.blood_group}, "
            f"ஒவ்வாமை: {p.allergies or 'இல்லை'}, நோய்கள்: {p.conditions or 'இல்லை'}, "
            f"அவசர தொடர்பு: {p.emergency_contact_name} ({p.emergency_contact_phone})."
            if is_tamil
            else f"Medical ID: {user_account.name}, Age {p.age}, Blood Group {p.blood_group}, "
            f"Allergies: {p.allergies or 'None'}, Conditions: {p.conditions or 'None'}, "
            f"Emergency Contact: {p.emergency_contact_name} ({p.emergency_contact_phone})."
        )
        return {
            "reply": reply,
            "chips": chips,
            "actions": [{"type": "link", "label": "Edit Medical ID", "value": "/user/profile"}],
        }

    # 9. Request history (last 5)
    if intent == "request_history":
        items = (
            Incident.query.filter_by(user_id=user_account.id)
            .order_by(Incident.created_at.desc())
            .limit(5)
            .all()
        )
        if not items:
            return {
                "reply": "முந்தைய SOS கோரிக்கைகள் எதுவும் இல்லை." if is_tamil else "You have no past SOS requests.",
                "chips": chips,
                "actions": [],
            }
        lines = [f"- {format_ist(i.created_at)}: {i.status} (Sev {i.predicted_severity})" for i in items]
        reply = ("சமீபத்திய கோரிக்கைகள்:\n" if is_tamil else "Last requests:\n") + "\n".join(lines)
        return {
            "reply": reply,
            "chips": chips,
            "actions": [{"type": "link", "label": "Full History", "value": "/user/history"}],
        }

    # 10. How SOS works & cancel
    if intent == "how_sos_works":
        reply = (
            "சிவப்பு SOS பொத்தானை அழுத்தினால் 5 வினாடி கவுண்டவுன் தொடங்கும். "
            "தவறாக அழுத்தியிருந்தால் அந்த 5 வினாடிகளுக்குள் 'Cancel Countdown' அழுத்தி உடனே நிறுத்தலாம். "
            "5 வினாடிகள் முடிந்ததும் உங்கள் கோரிக்கை செயலுக்கு வரும் — உங்கள் நேரடி GPS இருப்பிடமும் விவரங்களும் முதலில் மிக அருகிலுள்ள ஆன்லைன் ஆம்புலன்ஸுக்கு அனுப்பப்படும்; பதில் இல்லையெனில் அடுத்த அருகிலுள்ள ஆம்புலன்ஸுக்கு நகரும். "
            "பிறகு ரத்து செய்ய வேண்டுமெனில் SOS திரையில் 'Cancel Active SOS' பொத்தானை அழுத்தலாம்."
            if is_tamil
            else "When you press the red SOS button, a 5-second countdown starts. "
            "You can tap 'Cancel Countdown' during those 5 seconds if it was pressed by mistake. "
            "After the 5 seconds finish, your request becomes active: your live GPS location and Medical ID details are sent to the nearest available ambulance first, "
            "and if there is no response, it moves to the next nearest online ambulance. "
            "If you need to cancel after it becomes active, tap 'Cancel Active SOS' on the SOS screen."
        )
        sos_chips = (
            ["What happens after I press SOS?", "Where is my ambulance?", "Emergency numbers"]
            if not is_tamil
            else ["என் ஆம்புலன்ஸ் எங்கே?", "அவசர எண்கள்", "அருகிலுள்ள மருத்துவமனைகள்"]
        )
        return {
            "reply": reply,
            "chips": sos_chips,
            "actions": [{"type": "link", "label": "Open SOS Screen", "value": "/user"}],
        }

    # 11. Basic first-aid (no medicine/dosage advice)
    if intent == "first_aid":
        reply = (
            "முதலில் 108 அல்லது 112 ஐ அழைக்கவும்.\n"
            "• அதிக ரத்தப்போக்கு: சுத்தமான துணியால் உறுதியாக அழுத்தவும்.\n"
            "• தீக்காயம்: 10–20 நிமிடம் குளிர்ந்த ஓடும் நீரில் வைக்கவும்.\n"
            "• மூச்சுத் திணறல் (Choking): இருமச் சொல்லவும்; தேவைப்பட்டால் 5 முதுகு தட்டல்கள்.\n"
            "• மயக்கம்: காற்றோட்டமான இடத்தில் படுக்க வைத்து கால்களை சற்று உயர்த்தவும்.\n"
            "• எலும்பு முறிவு சந்தேகம்: அசைக்காமல் தாங்கி வைக்கவும்.\n"
            "• CPR: மூச்சில்லாத நபருக்கு மார்பின் நடுவில் நிமிடத்திற்கு 100–120 முறை அழுத்தவும்."
            if is_tamil
            else "Call 108 or 112 first.\n"
            "• Heavy bleeding: Apply firm, direct pressure with a clean cloth.\n"
            "• Burns: Cool under running water for 10–20 minutes; do not apply ice or butter.\n"
            "• Choking: Encourage coughing; if unable to breathe, give 5 back blows / abdominal thrusts.\n"
            "• Fainting: Lay the person flat and raise legs slightly if no injury is suspected.\n"
            "• Suspected fracture: Keep the limb still and supported; do not force alignment.\n"
            "• CPR basics: If unresponsive and not breathing, push hard and fast in the center of the chest (100–120/min)."
        )
        return {
            "reply": reply,
            "chips": chips,
            "actions": [{"type": "link", "label": "First-Aid Page", "value": "/user/first-aid"}],
        }

    # 12. Greetings / thanks / help
    reply = (
        "வணக்கம்! நான் RESQ360 உதவியாளர். உங்கள் ஆம்புலன்ஸ் இருப்பிடம், டிரைவர் விவரம், கோரிக்கை நிலை, மருத்துவமனைகள், அவசர எண்கள் மற்றும் முதலுதவி குறித்து உதவ முடியும்."
        if is_tamil
        else "Hello! I'm the RESQ360 assistant. I can help with your ambulance location, driver details, request status, available ambulances, nearby hospitals, emergency numbers, Medical ID, and first-aid basics."
    )
    return {"reply": reply, "chips": chips, "actions": []}
