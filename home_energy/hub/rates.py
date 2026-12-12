"""Today's import and export rates per half-hour, using the same rules as the analysis:
Octopus API rates (if [tariff] use_api_rates and the Octopus keys are in .env), else the bill
rates in [tariff] import_overrides, else [tariff.fallback]."""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from ..config import Period
from ..octopus import tariff_frame


def day_slots(day: date, tz: str) -> pd.DatetimeIndex:
    return Period(day, day, tz).slots()


def today_rates(cfg: dict, secrets, day: date, allow_fetch: bool = True) -> pd.DataFrame:
    tz = cfg["site"]["timezone"]
    slots = day_slots(day, tz)
    df = tariff_frame(slots, cfg)
    imp = exp = pd.Series(np.nan, index=slots)
    df["source"] = "config"
    keys = ("OCTOPUS_API_KEY", "OCTOPUS_ACCOUNT", "IMPORT_MPAN")
    if cfg["tariff"].get("use_api_rates") and all(secrets.get(k) for k in keys):
        try:
            from ..octopus import Octopus
            oc = Octopus(secrets["OCTOPUS_API_KEY"], allow_fetch)
            acct = oc.account(secrets["OCTOPUS_ACCOUNT"])
            period = Period(day, day, tz)
            imp, _ = oc.rates_for_slots(acct, secrets["IMPORT_MPAN"], period, slots)
            if secrets.get("EXPORT_MPAN"):
                exp, _ = oc.rates_for_slots(acct, secrets["EXPORT_MPAN"], period, slots)
        except Exception:  # noqa: BLE001 - any failure: use the configured rates
            imp = exp = pd.Series(np.nan, index=slots)
    df.loc[imp.notna().values, "source"] = "octopus"
    ds = day.isoformat()
    for ov in cfg["tariff"].get("import_overrides", []):
        if ov["from"] <= ds and (not ov.get("to") or ds < ov["to"]):
            imp = imp.mask(imp.isna(), pd.Series(np.where(df["is_offpeak"], ov["cheap"], ov["peak"]), index=slots))
    df["import_rate_p"] = imp.fillna(df["fallback_import_p"]).astype(float)
    df["export_rate_p"] = exp.fillna(df["fallback_export_p"]).astype(float)
    return df[["local_time", "is_offpeak", "import_rate_p", "export_rate_p", "source"]]


def rate_at(rates: pd.DataFrame, when: pd.Timestamp) -> dict:
    """The rates of the half-hour containing `when`, and when they next change."""
    when = pd.Timestamp(when).tz_convert("UTC")
    i = max(0, min(len(rates) - 1, rates.index.searchsorted(when, side="right") - 1))
    row = rates.iloc[i]
    nxt = None
    for j in range(i + 1, len(rates)):
        r = rates.iloc[j]
        if r.import_rate_p != row.import_rate_p or r.export_rate_p != row.export_rate_p:
            nxt = {"at": r.local_time.strftime("%H:%M"), "import_p": round(float(r.import_rate_p), 2),
                   "export_p": round(float(r.export_rate_p), 2)}
            break
    return {"import_p": round(float(row.import_rate_p), 2), "export_p": round(float(row.export_rate_p), 2),
            "offpeak": bool(row.is_offpeak), "source": row.source, "next": nxt}
