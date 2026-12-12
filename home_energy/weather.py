"""Weather: Open-Meteo historical archive (hourly, UTC) -> half-hour slots.
Wind for the turbine model; sunshine and solar radiation for the report."""
from __future__ import annotations

import numpy as np
import pandas as pd
import requests

from .config import CACHE, Period
from .http import cached, get_json

URL = "https://archive-api.open-meteo.com/v1/archive"
SUN_VARS = ["shortwave_radiation", "sunshine_duration"]


def open_meteo(lat: str, lon: str, period: Period, allow_fetch: bool = True) -> pd.DataFrame:
    # pad a day either side so interpolation covers the period edges
    start = (period.start_utc - pd.Timedelta(days=1)).date()
    end = (period.end_utc + pd.Timedelta(days=1)).date()
    path = CACHE / "weather" / f"openmeteo_{start}_{end}.json"
    params = {"latitude": lat, "longitude": lon, "start_date": str(start), "end_date": str(end),
              "hourly": ",".join(["wind_speed_10m", "wind_speed_100m", "wind_direction_10m"] + SUN_VARS),
              "wind_speed_unit": "ms", "timezone": "UTC"}
    fetch = lambda: get_json(requests.Session(), URL, "Open-Meteo", params)
    j = cached(path, fetch, allow_fetch)
    if allow_fetch and not all(k in j["hourly"] for k in SUN_VARS):
        j = cached(path, fetch, allow_fetch, refresh=True)  # older cache without sunlight
    h = j["hourly"]
    n = len(h["time"])
    return pd.DataFrame({
        "v10": h["wind_speed_10m"], "v100": h["wind_speed_100m"], "dir10": h["wind_direction_10m"],
        # W/m2, mean over the preceding hour; seconds of sunshine in the preceding hour
        "ghi": h.get("shortwave_radiation", [None] * n),
        "sun_s": h.get("sunshine_duration", [None] * n),
    }, index=pd.to_datetime(h["time"]).tz_localize("UTC")).astype(float)


def to_slots(hourly: pd.DataFrame, slots: pd.DatetimeIndex) -> pd.DataFrame:
    """Interpolate to each slot's midpoint. Direction is interpolated as a vector."""
    rad = np.deg2rad(hourly["dir10"])
    h = pd.DataFrame({"v10": hourly["v10"], "v100": hourly["v100"],
                      "u": -hourly["v10"] * np.sin(rad), "w": -hourly["v10"] * np.cos(rad)})
    # sunlight values describe the hour BEFORE their timestamp: centre them on that hour
    sun = pd.DataFrame({"ghi": hourly["ghi"], "sun_frac": hourly["sun_s"] / 3600})
    sun.index = sun.index - pd.Timedelta(minutes=30)
    mids = slots + pd.Timedelta(minutes=15)
    both = h.reindex(h.index.union(mids)).interpolate(method="time", limit_area="inside")
    s = both.loc[mids]
    sb = sun.reindex(sun.index.union(mids)).interpolate(method="time", limit_area="inside").loc[mids]
    out = pd.DataFrame({
        "v10": s["v10"].values, "v100": s["v100"].values,
        "dir10": (np.rad2deg(np.arctan2(-s["u"], -s["w"])) % 360).values,
        "ghi_wm2": sb["ghi"].clip(lower=0).values,          # solar radiation on flat ground
        "sunshine_h": (sb["sun_frac"].clip(0, 1) * 0.5).values,  # hours of sunshine in the slot
    }, index=slots)
    return out


def load_wind(cfg: dict, secrets, period: Period, slots: pd.DatetimeIndex, allow_fetch: bool) -> pd.DataFrame:
    src = cfg["weather"]["source"]
    if src == "open-meteo":
        secrets.require("LAT", "LON")
        return to_slots(open_meteo(secrets["LAT"], secrets["LON"], period, allow_fetch), slots)
    if src == "csv":
        # Planned: read your anemometer CSV (timestamp, speed m/s at a known height, direction).
        raise NotImplementedError("weather.source = 'csv' is not built yet")
    raise SystemExit(f"Unknown weather.source: {src}")
