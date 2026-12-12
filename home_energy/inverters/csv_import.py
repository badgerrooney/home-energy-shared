"""CSV plug-in: any battery/inverter brand, from exported half-hourly (or finer) data.

Put CSV files in <instance>/data/<[csv] folder>/ (default data/inverter/). Columns (header row):
  time                    local time of the start of each interval, e.g. 2026-11-01 13:30
  solar_kwh               energy generated in the interval
  battery_charge_kwh      energy into the battery
  battery_discharge_kwh   energy out of the battery
  soc_pct                 (optional) battery level at the start of the interval
Intervals shorter than 30 minutes are added up; files may overlap (later rows win).
Grid import/export always come from your Octopus meter, so they are not needed here.
No forced-export control: the Axle guard can't switch this battery.
"""
from __future__ import annotations

import pandas as pd

from ..config import DATA
from . import FLOWS, Inverter

COLS = {"solar_kwh": "solar_kwh", "battery_charge_kwh": "batt_charge_kwh", "battery_discharge_kwh": "batt_discharge_kwh"}


class CsvInverter(Inverter):
    name = "csv"

    def _read(self) -> pd.DataFrame:
        folder = DATA / (self.cfg.get("csv") or {}).get("folder", "inverter")
        frames = []
        for f in sorted(folder.glob("*.csv")) if folder.exists() else []:
            df = pd.read_csv(f)
            if "time" not in df.columns:
                raise SystemExit(f"{f.name}: needs a 'time' column (see the CSV plug-in notes)")
            frames.append(df)
        if not frames:
            return pd.DataFrame(columns=["time", *COLS, "soc_pct"])
        df = pd.concat(frames, ignore_index=True)
        t = pd.to_datetime(df["time"])
        if t.dt.tz is None:
            t = t.dt.tz_localize(self.cfg["site"]["timezone"], ambiguous="infer", nonexistent="shift_forward")
        df.index = t.dt.tz_convert("UTC")
        return df[~df.index.duplicated(keep="last")].sort_index()

    def flows(self, slots: pd.DatetimeIndex) -> pd.DataFrame:
        df = self._read()
        out = pd.DataFrame(index=slots)
        for src, dst in COLS.items():
            col = pd.to_numeric(df.get(src), errors="coerce") if src in df else pd.Series(dtype=float)
            out[dst] = col.resample("30min").sum(min_count=1).reindex(slots) if len(col) else float("nan")
        for f in FLOWS:
            out[f] = float("nan")     # worked out from totals + meter (derive_flows)
        return out

    def measured(self, slots: pd.DatetimeIndex) -> pd.DataFrame:
        df = self._read()
        soc = pd.to_numeric(df["soc_pct"], errors="coerce") if "soc_pct" in df else pd.Series(dtype=float)
        return pd.DataFrame({"soc_pct": soc.resample("30min").first().reindex(slots) if len(soc) else float("nan")}, index=slots)
