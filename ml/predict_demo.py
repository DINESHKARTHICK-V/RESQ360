"""Demo script: load the trained RESQ360 model and predict 3 sample incidents."""

from __future__ import annotations

import json
from pathlib import Path

import joblib
import pandas as pd

from ml.features import extract_features

ROOT_DIR = Path(__file__).resolve().parent.parent
MODEL_PATH = ROOT_DIR / "models" / "best_model.pkl"
META_PATH = ROOT_DIR / "models" / "model_metadata.json"

DISPATCH_MAP = {
    1: "Low Priority — Traffic Control / Single Patrol Unit",
    2: "Moderate Priority — Police + Nearest Standby Ambulance",
    3: "High Priority — Ambulance + Traffic Police + Highway Patrol",
    4: "Critical Priority — Multi-Agency Dispatch (Ambulance + Police + Fire/Rescue)",
}


def main() -> None:
    if not MODEL_PATH.exists():
        raise FileNotFoundError(f"Trained model not found at {MODEL_PATH}. Run `python -m ml.train` first.")

    model = joblib.load(MODEL_PATH)
    metadata = json.loads(META_PATH.read_text(encoding="utf-8")) if META_PATH.exists() else {}
    class_labels = [int(c) for c in getattr(model, "classes_", metadata.get("class_labels", [1, 2, 3, 4]))]

    sample_incidents = [
        {
            "name": "Incident 1 — Clear Midday Urban Crossing (CA)",
            "Start_Time": "2023-02-14 13:15:00",
            "Start_Lat": 34.0522,
            "Start_Lng": -118.2437,
            "State": "CA",
            "Temperature(F)": 72.0,
            "Wind_Chill(F)": 72.0,
            "Humidity(%)": 42.0,
            "Pressure(in)": 30.05,
            "Visibility(mi)": 10.0,
            "Wind_Speed(mph)": 6.0,
            "Precipitation(in)": 0.0,
            "Weather_Condition": "Clear",
            "Traffic_Signal": True,
            "Crossing": True,
            "Junction": False,
            "Stop": False,
        },
        {
            "name": "Incident 2 — Rainy Evening Rush-Hour Junction (TX)",
            "Start_Time": "2023-01-19 17:45:00",
            "Start_Lat": 29.7604,
            "Start_Lng": -95.3698,
            "State": "TX",
            "Temperature(F)": 58.0,
            "Wind_Chill(F)": 56.0,
            "Humidity(%)": 90.0,
            "Pressure(in)": 29.78,
            "Visibility(mi)": 3.0,
            "Wind_Speed(mph)": 14.0,
            "Precipitation(in)": 0.18,
            "Weather_Condition": "Heavy Rain",
            "Traffic_Signal": False,
            "Crossing": False,
            "Junction": True,
            "Stop": False,
        },
        {
            "name": "Incident 3 — Late-Night Snow/Ice Highway Segment (OH)",
            "Start_Time": "2023-01-07 02:30:00",
            "Start_Lat": 41.4993,
            "Start_Lng": -81.6944,
            "State": "OH",
            "Temperature(F)": 24.0,
            "Wind_Chill(F)": 12.0,
            "Humidity(%)": 88.0,
            "Pressure(in)": 29.55,
            "Visibility(mi)": 1.5,
            "Wind_Speed(mph)": 18.0,
            "Precipitation(in)": 0.10,
            "Weather_Condition": "Snow",
            "Traffic_Signal": False,
            "Crossing": False,
            "Junction": True,
            "Stop": False,
        },
    ]

    raw_df = pd.DataFrame(sample_incidents)
    X_demo = extract_features(raw_df)

    preds = model.predict(X_demo)
    probs = model.predict_proba(X_demo)

    print(f"Loaded model: {metadata.get('best_model_name', type(model).__name__)}")
    print("Note: Severity (1-4) reflects predicted traffic impact delay, not injury severity.\n")

    for idx, incident in enumerate(sample_incidents):
        pred_sev = int(preds[idx])
        prob_str = ", ".join(f"Sev {cls}: {p:.2%}" for cls, p in zip(class_labels, probs[idx]))
        print(f"--- {incident['name']} ---")
        print(f"  Predicted Severity : {pred_sev}")
        print(f"  Class Probabilities: {prob_str}")
        print(f"  Dispatch Priority  : {DISPATCH_MAP.get(pred_sev, 'Standard Dispatch')}\n")


if __name__ == "__main__":
    main()
