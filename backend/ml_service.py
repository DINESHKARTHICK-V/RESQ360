"""ML inference service for RESQ360 backend using shared ml/ feature extraction."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import joblib
import pandas as pd
import requests

from ml.features import extract_features

ROOT_DIR = Path(__file__).resolve().parent.parent
MODEL_PATH = ROOT_DIR / "models" / "best_model.pkl"
META_PATH = ROOT_DIR / "models" / "model_metadata.json"

PRIORITY_CONFIG = {
    1: {
        "priority_label": "Low",
        "agencies": ["Traffic Police"],
    },
    2: {
        "priority_label": "Moderate",
        "agencies": ["Ambulance", "Traffic Police"],
    },
    3: {
        "priority_label": "High",
        "agencies": ["Ambulance", "Police", "Highway Patrol"],
    },
    4: {
        "priority_label": "Critical",
        "agencies": ["Ambulance", "Police", "Fire & Rescue"],
    },
}

DEFAULT_WEATHER = {
    "Temperature(F)": 82.0,
    "Wind_Chill(F)": 82.0,
    "Humidity(%)": 68.0,
    "Pressure(in)": 29.88,
    "Visibility(mi)": 6.0,
    "Wind_Speed(mph)": 7.0,
    "Precipitation(in)": 0.0,
    "Weather_Condition": "Clear",
}


def _wmo_code_to_condition(code: int | float | None) -> str:
    """Map WMO weather code from Open-Meteo into Weather_Condition strings."""
    if code is None:
        return "Clear"
    c = int(code)
    if c in (0, 1):
        return "Clear"
    if c in (2, 3):
        return "Cloudy"
    if c in (45, 48):
        return "Fog"
    if c in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return "Rain"
    if c in (71, 73, 75, 77, 85, 86):
        return "Snow"
    if c in (95, 96, 99):
        return "Thunderstorm"
    return "Other"


def fetch_current_weather(lat: float, lng: float) -> tuple[dict, str]:
    """Fetch live weather from Open-Meteo with a short timeout; fall back to defaults."""
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat:.4f}&longitude={lng:.4f}"
        "&current=temperature_2m,relative_humidity_2m,surface_pressure,"
        "wind_speed_10m,precipitation,visibility,weather_code"
    )
    try:
        resp = requests.get(url, timeout=1.5)
        resp.raise_for_status()
        cur = resp.json().get("current") or {}

        temp_c = cur.get("temperature_2m")
        temp_f = (float(temp_c) * 9.0 / 5.0 + 32.0) if temp_c is not None else DEFAULT_WEATHER["Temperature(F)"]
        humidity = float(cur["relative_humidity_2m"]) if cur.get("relative_humidity_2m") is not None else DEFAULT_WEATHER["Humidity(%)"]
        pressure_hpa = cur.get("surface_pressure")
        pressure_in = (float(pressure_hpa) * 0.02953) if pressure_hpa is not None else DEFAULT_WEATHER["Pressure(in)"]
        vis_m = cur.get("visibility")
        vis_mi = (float(vis_m) / 1609.34) if vis_m is not None else DEFAULT_WEATHER["Visibility(mi)"]
        wind_kmh = cur.get("wind_speed_10m")
        wind_mph = (float(wind_kmh) * 0.621371) if wind_kmh is not None else DEFAULT_WEATHER["Wind_Speed(mph)"]
        precip_mm = cur.get("precipitation")
        precip_in = (float(precip_mm) / 25.4) if precip_mm is not None else DEFAULT_WEATHER["Precipitation(in)"]
        condition = _wmo_code_to_condition(cur.get("weather_code"))

        return {
            "Temperature(F)": round(temp_f, 2),
            "Wind_Chill(F)": round(temp_f, 2),
            "Humidity(%)": round(humidity, 2),
            "Pressure(in)": round(pressure_in, 3),
            "Visibility(mi)": round(vis_mi, 2),
            "Wind_Speed(mph)": round(wind_mph, 2),
            "Precipitation(in)": round(precip_in, 3),
            "Weather_Condition": condition,
        }, "open-meteo"
    except Exception:
        return dict(DEFAULT_WEATHER), "defaults"


class SeverityModelService:
    """Singleton wrapper around models/best_model.pkl."""

    def __init__(self) -> None:
        self.model = None
        self.model_name = "unavailable"
        self.class_labels = [1, 2, 3, 4]
        self.load()

    def load(self) -> None:
        if MODEL_PATH.exists():
            self.model = joblib.load(MODEL_PATH)
            self.class_labels = [int(c) for c in getattr(self.model, "classes_", [1, 2, 3, 4])]
            if META_PATH.exists():
                meta = json.loads(META_PATH.read_text(encoding="utf-8"))
                self.model_name = meta.get("best_model_name", type(self.model).__name__)
            else:
                self.model_name = type(self.model).__name__
        else:
            print(
                f"WARNING: {MODEL_PATH} not found. Starting with fallback priority. "
                "Run 'python -m ml.train' to train and save the model."
            )

    def predict_incident(
        self,
        lat: float,
        lng: float,
        state: str = "Unknown",
        reference_utc: datetime | None = None,
    ) -> dict:
        weather, weather_source = fetch_current_weather(lat, lng)
        if self.model is None:
            cfg = PRIORITY_CONFIG[2]
            return {
                "predicted_severity": 2,
                "probabilities": {"1": 0.0, "2": 1.0, "3": 0.0, "4": 0.0},
                "dispatch_priority": cfg["priority_label"],
                "recommended_agencies": cfg["agencies"],
                "weather_source": weather_source,
                "weather_snapshot": weather,
            }
        try:
            ist_tz = ZoneInfo("Asia/Kolkata")
        except ZoneInfoNotFoundError:
            ist_tz = timezone(timedelta(hours=5, minutes=30))

        utc_dt = reference_utc if reference_utc is not None else datetime.now(timezone.utc)
        if utc_dt.tzinfo is None:
            utc_dt = utc_dt.replace(tzinfo=timezone.utc)
        now_ist = utc_dt.astimezone(ist_tz)
        now_str = now_ist.strftime("%Y-%m-%d %H:%M:%S")

        raw_row = {
            "Start_Time": now_str,
            "Start_Lat": float(lat),
            "Start_Lng": float(lng),
            "State": state,
            **weather,
        }
        X_input = extract_features(pd.DataFrame([raw_row]))

        pred_sev = int(self.model.predict(X_input)[0])
        proba_arr = self.model.predict_proba(X_input)[0]
        probabilities = {str(cls): round(float(p), 4) for cls, p in zip(self.class_labels, proba_arr)}
        cfg = PRIORITY_CONFIG.get(pred_sev, PRIORITY_CONFIG[2])

        return {
            "predicted_severity": pred_sev,
            "probabilities": probabilities,
            "dispatch_priority": cfg["priority_label"],
            "recommended_agencies": cfg["agencies"],
            "weather_source": weather_source,
            "weather_snapshot": weather,
            "priority_note": "Contextual priority estimate based on US Accidents traffic-impact model (1-4), not clinical injury severity.",
        }


severity_service = SeverityModelService()
