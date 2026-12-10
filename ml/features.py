"""Shared feature definitions and feature extraction for RESQ360 severity prediction."""

from __future__ import annotations

import pandas as pd

ROAD_FEATURE_COLS = [
    "Amenity",
    "Bump",
    "Crossing",
    "Give_Way",
    "Junction",
    "No_Exit",
    "Railway",
    "Roundabout",
    "Station",
    "Stop",
    "Traffic_Calming",
    "Traffic_Signal",
    "Turning_Loop",
]

NUMERIC_FEATURE_COLS = [
    "Start_Lat",
    "Start_Lng",
    "Temperature(F)",
    "Wind_Chill(F)",
    "Humidity(%)",
    "Pressure(in)",
    "Visibility(mi)",
    "Wind_Speed(mph)",
    "Precipitation(in)",
    "hour",
    "day_of_week",
    "month",
    "is_weekend",
    "is_rush_hour",
    "is_night",
]

CATEGORICAL_FEATURE_COLS = [
    "State",
    "weather_group",
]

ALL_MODEL_FEATURES = NUMERIC_FEATURE_COLS + CATEGORICAL_FEATURE_COLS + ROAD_FEATURE_COLS


def map_weather_group(condition: object) -> str:
    """Map raw Weather_Condition strings into compact, low-cardinality categories."""
    if pd.isna(condition):
        return "Unknown"
    text = str(condition).strip().lower()
    if not text:
        return "Unknown"
    if any(k in text for k in ("thunder", "t-storm", "lightning", "tornado", "squall")):
        return "Thunderstorm"
    if any(k in text for k in ("snow", "sleet", "ice", "freezing", "wintry", "hail", "blizzard")):
        return "Snow_Ice"
    if any(k in text for k in ("rain", "drizzle", "shower")):
        return "Rain"
    if any(k in text for k in ("fog", "mist", "haze", "smoke")):
        return "Fog_Mist"
    if any(k in text for k in ("cloud", "overcast")):
        return "Cloudy"
    if any(k in text for k in ("wind", "dust", "sand", "blowing")):
        return "Windy_Dust"
    if any(k in text for k in ("clear", "fair", "sunny")):
        return "Clear"
    return "Other"


def extract_features(df: pd.DataFrame) -> pd.DataFrame:
    """Build leak-free model input features from raw incident fields."""
    out = df.copy()

    # Parse Start_Time (dataset mixes standard and fractional-second timestamps)
    start_dt = pd.to_datetime(out["Start_Time"], format="mixed", errors="coerce")
    out["hour"] = start_dt.dt.hour
    out["day_of_week"] = start_dt.dt.dayofweek
    out["month"] = start_dt.dt.month
    out["is_weekend"] = (out["day_of_week"] >= 5).astype("float64")
    out.loc[out["day_of_week"].isna(), "is_weekend"] = float("nan")
    out["is_rush_hour"] = (
        out["hour"].isin([7, 8, 9, 16, 17, 18]) & (out["day_of_week"] < 5)
    ).astype("float64")
    out.loc[out["hour"].isna(), "is_rush_hour"] = float("nan")
    out["is_night"] = ((out["hour"] < 6) | (out["hour"] >= 20)).astype("float64")
    out.loc[out["hour"].isna(), "is_night"] = float("nan")

    if "weather_group" not in out.columns:
        raw_weather = out["Weather_Condition"] if "Weather_Condition" in out.columns else None
        if raw_weather is not None:
            out["weather_group"] = raw_weather.map(map_weather_group)
        else:
            out["weather_group"] = "Unknown"

    for col in ROAD_FEATURE_COLS:
        if col not in out.columns:
            out[col] = 0
        elif pd.api.types.is_bool_dtype(out[col]):
            out[col] = out[col].astype("int64")
        elif pd.api.types.is_numeric_dtype(out[col]):
            out[col] = out[col].fillna(0).astype("int64")
        else:
            out[col] = (
                out[col]
                .astype(str)
                .str.strip()
                .str.lower()
                .isin(["true", "1", "yes"])
                .astype("int64")
            )

    if "State" in out.columns:
        out["State"] = (
            out["State"]
            .astype(object)
            .where(out["State"].notna(), "Unknown")
            .astype(str)
            .str.strip()
            .astype(object)
        )
    else:
        out["State"] = pd.Series(["Unknown"] * len(out), index=out.index, dtype=object)

    out["weather_group"] = out["weather_group"].fillna("Unknown").astype(object)

    for col in NUMERIC_FEATURE_COLS:
        if col not in out.columns:
            out[col] = float("nan")
        else:
            out[col] = pd.to_numeric(out[col], errors="coerce")

    return out[ALL_MODEL_FEATURES]
