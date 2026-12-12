"""Turbine power model and per-half-hour valuation."""
from __future__ import annotations

import numpy as np
import pandas as pd

SLOT_H = 0.5


def hub_speed(wx: pd.DataFrame, t: dict, speed_factor: float) -> tuple[pd.Series, pd.Series]:
    v10, v100 = wx["v10"], wx["v100"]
    with np.errstate(divide="ignore", invalid="ignore"):
        alpha = np.log(v100 / v10) / np.log(10.0)
    ok = np.isfinite(alpha) & (v10 > 0) & (v100 > 0)
    alpha = alpha.where(ok, t["alpha_default"]).clip(t["alpha_min"], t["alpha_max"])
    v = v10 * (t["hub_height_m"] / 10.0) ** alpha * speed_factor
    return v, alpha


def power_w(v: pd.Series, t: dict) -> pd.Series:
    p = 0.5 * t["air_density"] * t["rotor_area_m2"] * t["cp"] * v ** 3
    p = p.clip(upper=t["rated_w"])
    return p.where((v >= t["cut_in_ms"]) & (v < t["cut_out_ms"]), 0.0).fillna(0.0)


def turbine(wx: pd.DataFrame, t: dict, speed_factor: float) -> pd.DataFrame:
    v, alpha = hub_speed(wx, t, speed_factor)
    p = power_w(v, t)
    gross = p * SLOT_H / 1000 * t["energy_derate"]
    standby = t["standby_w"] * SLOT_H / 1000
    return pd.DataFrame({"alpha": alpha, "v_hub": v, "turbine_w": p,
                         "turbine_gross_kwh": gross, "turbine_net_kwh": gross - standby})


def value(df: pd.DataFrame, net: pd.Series, cfg: dict) -> pd.DataFrame:
    """Allocate each slot's net turbine kWh. Rates in p/kWh; values in pence.

    net > 0: first offsets that slot's import; surplus is exported (base) or, in the
             upper bound, stored when SOC < soc_full and valued at the peak import rate
             after round-trip losses. Export is capped by export_limit_kw.
    net < 0: standby draw first eats existing export, then adds import.
    """
    imp = df["import_kwh"].fillna(0.0)
    exp = df["export_kwh"].fillna(0.0)
    ir, er, pk = df["import_rate_p"], df["export_rate_p"], df["peak_import_rate_p"]
    pos, neg = net.clip(lower=0), (-net).clip(lower=0)

    displaced = np.minimum(pos, imp)
    surplus = pos - displaced

    limit = cfg["grid"].get("export_limit_kw") or 0
    headroom = (limit * SLOT_H - exp).clip(lower=0) if limit > 0 else pd.Series(np.inf, index=net.index)

    base_exp = np.minimum(surplus, headroom)
    base_curt = surplus - base_exp

    sb_from_exp = np.minimum(neg, exp)
    sb_import = neg - sb_from_exp
    standby_cost = sb_from_exp * er + sb_import * ir

    b = cfg["battery"]
    # room in the battery this slot (actual SOC; unknown SOC = no room)
    room = ((b["soc_full_pct"] - df["soc_pct"]) / 100 * b["capacity_kwh"]).clip(lower=0).fillna(0.0)
    stored = np.minimum(surplus, room)
    ub_exp = np.minimum(surplus - stored, headroom)
    ub_curt = surplus - stored - ub_exp
    eff = b["round_trip_eff"]

    # realistic battery case: stored energy (after losses) is carried through the "battery day"
    # (05:30-05:30 local). In the forced-export window, whatever would lift the battery above the
    # export floor is exported at that slot's rate; otherwise it displaces later peak-rate import;
    # whatever is left at the end of the day only means less cheap overnight charging.
    r = _battery_days(df, stored * eff, imp - displaced, exp, ir, er, df["cheap_import_rate_p"], b)

    off = df["is_offpeak"]
    out = pd.DataFrame({
        "displaced_peak_kwh": displaced.where(~off, 0.0),
        "displaced_cheap_kwh": displaced.where(off, 0.0),
        "exported_kwh": base_exp,
        "curtailed_kwh": base_curt,
        "standby_from_export_kwh": sb_from_exp,
        "standby_import_kwh": sb_import,
        "ub_stored_kwh": stored,
        "ub_exported_kwh": ub_exp,
        "ub_curtailed_kwh": ub_curt,
        "real_stored_to_export_kwh": r["export_kwh"],
        "real_stored_to_peak_kwh": r["peak_kwh"],
        "real_stored_to_cheap_kwh": r["cheap_kwh"],
        "real_export_p": r["export_p"],
        "real_peak_p": r["peak_p"],
        "real_cheap_p": r["cheap_p"],
    })
    out["value_displaced_peak_p"] = out["displaced_peak_kwh"] * ir
    out["value_displaced_cheap_p"] = out["displaced_cheap_kwh"] * ir
    out["value_exported_p"] = base_exp * er
    out["standby_cost_p"] = standby_cost
    out["value_base_p"] = displaced * ir + base_exp * er - standby_cost
    out["value_real_p"] = (displaced * ir + r["export_p"] + r["peak_p"] + r["cheap_p"]
                           + ub_exp * er - standby_cost)
    out["value_upper_p"] = displaced * ir + stored * eff * pk + ub_exp * er - standby_cost
    return out


def _in_window(local: pd.Series, start: str, end: str) -> np.ndarray:
    mins = (local.dt.hour * 60 + local.dt.minute).values
    a, b = (int(x.split(":")[0]) * 60 + int(x.split(":")[1]) for x in (start, end))
    return (mins >= a) & (mins < b) if a < b else (mins >= a) | (mins < b)


def _battery_days(df, stored_eff, import_left, export, ir, er, cheap_rate, b) -> pd.DataFrame:
    """Walk each battery day in order, carrying the turbine energy added to the battery.
    Value is credited in the slot where it lands. Returns kWh and pence per route:
    export (forced export above the floor), peak (displaces later peak import), cheap (left over)."""
    n = len(df)
    res = {k: np.zeros(n) for k in ("export_kwh", "export_p", "peak_kwh", "peak_p", "cheap_kwh", "cheap_p")}
    local = df["local_time"]
    bday = (local - pd.Timedelta(hours=5, minutes=30)).dt.date.values
    fe = b.get("forced_export_floor_pct")
    if fe is not None:
        win = _in_window(local, b["forced_export_start"], b["forced_export_end"])
        slot_cap = b["forced_export_max_kw"] * SLOT_H
    else:
        win = np.zeros(n, dtype=bool)
        slot_cap = 0.0
    cap = b["capacity_kwh"]
    st, left, ex = stored_eff.values, import_left.values, export.fillna(0.0).values
    soc = df["soc_pct"].values
    off, rate, erate, cr = df["is_offpeak"].values, ir.values, er.values, cheap_rate.values
    pool, last = 0.0, 0
    for i in range(n):
        if i and bday[i] != bday[i - 1]:
            if pool > 0:
                res["cheap_kwh"][i - 1] += pool
                res["cheap_p"][i - 1] += pool * cr[i - 1]
            pool = 0.0
        if pool > 0 and win[i] and not np.isnan(soc[i]):
            above_floor = soc[i] / 100 * cap + pool - fe / 100 * cap
            use = min(pool, max(0.0, above_floor), max(0.0, slot_cap - ex[i]))
            if use > 0:
                res["export_kwh"][i] += use
                res["export_p"][i] += use * erate[i]
                pool -= use
        if pool > 0 and not off[i] and left[i] > 0:
            use = min(pool, left[i])
            res["peak_kwh"][i] += use
            res["peak_p"][i] += use * rate[i]
            pool -= use
        pool += st[i]  # stored this slot is available from the next slot
        last = i
    if pool > 0 and n:
        res["cheap_kwh"][last] += pool
        res["cheap_p"][last] += pool * cr[last]
    return pd.DataFrame(res, index=df.index)
