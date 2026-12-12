"""Battery/inverter plug-ins. Pick one with [inverter] provider in config.

Every plug-in gives the analysis the same things, from its own API or files:
  fetch(periods, soc_days) -> {"todo": n}   get what's missing (respecting the brand's API limits)
  flows(slots)    -> DataFrame, kWh per half-hour: solar_kwh, batt_charge_kwh, batt_discharge_kwh and,
                     if the brand reports them, the detailed flows in FLOWS (else NaN)
  measured(slots) -> DataFrame: soc_pct (measured readings), NaN where unknown
  day_soc(day)    -> [(HH:MM, SOC %), ...] for one day (the monthly check), or []
  forced_export() -> ForcedExport control, or None if the brand can't (the Axle guard needs it)
Missing detailed flows are worked out from the totals and the meter (see derive_flows).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

FLOWS = ["pv_home", "pv_batt", "pv_grid", "grid_home", "grid_batt", "batt_home", "batt_grid"]
TOTALS = ["solar_kwh", "batt_charge_kwh", "batt_discharge_kwh"]


class ForcedExport:
    """Switch the battery's forced export (scheduled discharge to the grid) on or off."""

    calls = 0

    def read(self) -> bool:                 # pragma: no cover - interface
        raise NotImplementedError

    def write(self, on: bool) -> bool:      # pragma: no cover - interface
        raise NotImplementedError


class Inverter:
    name = "none"

    def __init__(self, cfg: dict, secrets, allow_fetch: bool = True):
        self.cfg, self.secrets, self.allow_fetch = cfg, secrets, allow_fetch

    def fetch(self, periods, soc_days) -> dict:
        return {"todo": 0}

    def flows(self, slots: pd.DatetimeIndex) -> pd.DataFrame:
        return pd.DataFrame(np.nan, index=slots, columns=TOTALS + FLOWS)

    def measured(self, slots: pd.DatetimeIndex) -> pd.DataFrame:
        return pd.DataFrame({"soc_pct": np.nan}, index=slots)

    def day_soc(self, day) -> list:
        return []

    def forced_export(self) -> ForcedExport | None:
        return None


def get(cfg: dict, secrets, allow_fetch: bool = True) -> Inverter:
    name = (cfg.get("inverter") or {}).get("provider", "givenergy")
    if name == "givenergy":
        from .givenergy import GivEnergyInverter
        return GivEnergyInverter(cfg, secrets, allow_fetch)
    if name == "ecoflow":
        from .ecoflow import EcoFlowInverter
        return EcoFlowInverter(cfg, secrets, allow_fetch)
    if name == "csv":
        from .csv_import import CsvInverter
        return CsvInverter(cfg, secrets, allow_fetch)
    raise SystemExit(f'Unknown [inverter] provider "{name}": use givenergy, ecoflow or csv')


def derive_flows(fl: pd.DataFrame, imp: pd.Series, exp: pd.Series) -> pd.DataFrame:
    """Fill the detailed flows from totals + meter where a brand only reports totals.
    Battery-to-grid is what the meter exported beyond solar; the battery's charge comes from
    solar first, then the grid."""
    out = fl.copy()
    need = out["pv_home"].isna() & out["solar_kwh"].notna()
    if not need.any():
        return out
    s, c, d = out["solar_kwh"].clip(lower=0), out["batt_charge_kwh"].clip(lower=0), out["batt_discharge_kwh"].clip(lower=0)
    e, i = exp.fillna(0).clip(lower=0), imp.fillna(0).clip(lower=0)
    pv_batt = np.minimum(s, c)
    grid_batt = (c - pv_batt).clip(lower=0)
    pv_grid = np.minimum((s - pv_batt).clip(lower=0), e)
    batt_grid = np.minimum(d, (e - pv_grid).clip(lower=0))
    calc = {"pv_batt": pv_batt, "grid_batt": grid_batt, "pv_grid": pv_grid, "batt_grid": batt_grid,
            "batt_home": (d - batt_grid).clip(lower=0), "pv_home": (s - pv_batt - pv_grid).clip(lower=0),
            "grid_home": (i - grid_batt).clip(lower=0)}
    for k, v in calc.items():
        out.loc[need, k] = v[need]
    return out


def reconstruct_soc(fl: pd.DataFrame, soc_measured: pd.Series, b: dict) -> pd.Series:
    """SOC % from battery charge/discharge totals, reset to the measured value wherever one exists."""
    cap, lo = b["capacity_kwh"], b.get("min_soc_pct", 4)
    eta = math.sqrt(b["round_trip_eff"])
    chg, dis = fl["batt_charge_kwh"].values, fl["batt_discharge_kwh"].values
    meas = soc_measured.values
    first = soc_measured.first_valid_index()
    soc = float(soc_measured[first]) if first is not None else 50.0
    out = np.full(len(fl), np.nan)
    for i in range(len(fl)):
        if not np.isnan(meas[i]):
            soc = meas[i]
        out[i] = soc
        if not (np.isnan(chg[i]) or np.isnan(dis[i])):
            soc = min(100.0, max(lo, soc + (chg[i] * eta - dis[i] / eta) / cap * 100))
    return pd.Series(out, index=fl.index).where(fl["batt_charge_kwh"].notna() | soc_measured.notna())


def frame(cfg: dict, secrets, slots: pd.DatetimeIndex, inv: Inverter | None = None) -> pd.DataFrame:
    """Everything the analysis needs from the battery/inverter, from cache or files."""
    inv = inv or get(cfg, secrets, allow_fetch=False)
    fl = inv.flows(slots).reindex(columns=TOTALS + FLOWS)
    me = inv.measured(slots)
    out = fl.copy()
    out["load_kwh"] = fl["pv_home"] + fl["grid_home"] + fl["batt_home"]
    out["soc_measured"] = me["soc_pct"]
    rec = reconstruct_soc(fl, me["soc_pct"], cfg["battery"])
    out["soc_pct"] = me["soc_pct"].fillna(rec)
    out["soc_source"] = np.where(me["soc_pct"].notna(), "measured", np.where(rec.notna(), "rebuilt", "none"))
    return out
