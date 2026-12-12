"""Battery & tariff analysis (no turbine): what the system did, what it could have done.

Strategies, all on the same half-hourly load and solar (from GivEnergy energy flows):
  actual    - your Octopus bill, from the meters
  replay    - the model re-running your current settings (checks the model against reality)
  fixed     - the best fixed settings for each month (overnight target, forced-export floor)
  dynamic   - a Predbat-style rule that sets each night's target and each evening's export
              floor from the previous 7 days (no hindsight)
  optimum   - the best possible battery schedule with perfect hindsight (dynamic programming):
              a ceiling no real controller reaches
"""
from __future__ import annotations

import math
from datetime import date

import numpy as np
import pandas as pd

from . import inverters, pipeline
from .config import Period, parse_hhmm
from .http import FetchError
from .octopus import Octopus
from .weather import open_meteo, to_slots


def _window(local: pd.Series, start: str, end: str) -> np.ndarray:
    a, b = parse_hhmm(start), parse_hhmm(end)
    mins = (local.dt.hour * 60 + local.dt.minute).values
    a, b = a.hour * 60 + a.minute, b.hour * 60 + b.minute
    return (mins >= a) & (mins < b) if a < b else (mins >= a) | (mins < b)


class Params:
    def __init__(self, cfg: dict, soc0_pct: float):
        b = cfg["battery"]
        self.cap = b["capacity_kwh"]
        self.lo = b["capacity_kwh"] * b.get("min_soc_pct", 4) / 100
        self.ec = self.ed = math.sqrt(b["round_trip_eff"])
        self.mc = b.get("max_charge_kw", 6.0) * 0.5
        self.md = b.get("max_discharge_kw", 6.0) * 0.5
        self.xc = b.get("forced_export_max_kw", 4.5) * 0.5
        self.soc0 = self.cap * soc0_pct / 100


def simulate(L, S, off, win, target_kwh, floor_kwh, P: Params, chg=None):
    """Rule-based battery: charge from grid to target in the cheap window (battery idle there),
    solar surplus to battery then export, battery covers load at peak, forced export in `win`
    down to the floor. Returns import, export, SOC (kWh at slot start)."""
    n = len(L)
    if chg is None:  # grid charging allowed throughout the cheap window
        chg = off
    imp, exp, socs = np.zeros(n), np.zeros(n), np.zeros(n)
    soc, cap, lo, ec, ed, mc, md, xc = P.soc0, P.cap, P.lo, P.ec, P.ed, P.mc, P.md, P.xc
    for i in range(n):
        socs[i] = soc
        net = L[i] - S[i]
        im = ex = put = dis = 0.0
        if net < 0:  # solar surplus: battery first, then export
            put = min(-net, mc, max(0.0, (cap - soc) / ec))
            soc += put * ec
            ex = -net - put
        elif off[i] and chg[i]:
            im = net
        else:
            dis = min(net, md, max(0.0, (soc - lo) * ed))
            soc -= dis / ed
            im = net - dis
        if off[i] and chg[i]:
            need = target_kwh[i] - soc
            if need > 0:
                draw = min(need / ec, mc - put)
                if draw > 0:
                    soc += draw * ec
                    im += draw
        elif win[i] and soc > floor_kwh[i]:
            extra = min(md - dis, max(0.0, xc - ex), (soc - floor_kwh[i]) * ed)
            if extra > 0:
                soc -= extra / ed
                ex += extra
        imp[i], exp[i] = im, min(ex, xc)
    return imp, exp, socs


def optimise(L, S, ir, er, P: Params, step: float = 0.1):
    """Perfect-hindsight minimum cost via backward dynamic programming on a SOC grid."""
    grid = np.arange(P.lo, P.cap + 1e-9, step)
    N, n = len(grid), len(L)
    d = grid[None, :] - grid[:, None]
    draw = np.where(d > 0, d / P.ec, 0.0)
    deliver = np.where(d < 0, -d * P.ed, 0.0)
    feas = (draw <= P.mc + 1e-9) & (deliver <= P.md + 1e-9)
    A = draw - deliver
    V = np.zeros(N)
    pol = np.empty((n, N), dtype=np.int16)
    rows = np.arange(N)
    big = np.where(feas, 0.0, np.inf)
    for t in range(n - 1, -1, -1):
        g = (L[t] - S[t]) + A
        cost = np.where(g > 0, g * ir[t], -np.minimum(-g, P.xc) * er[t])
        tot = cost + big + V[None, :]
        k = tot.argmin(axis=1)
        pol[t] = k
        V = tot[rows, k]
    s = int(np.abs(grid - P.soc0).argmin())
    imp, exp, socs = np.zeros(n), np.zeros(n), np.zeros(n)
    for t in range(n):
        socs[t] = grid[s]
        k = pol[t, s]
        g = (L[t] - S[t]) + A[s, k]
        if g > 0:
            imp[t] = g
        else:
            exp[t] = min(-g, P.xc)
        s = k
    return imp, exp, socs


def _dynamic_settings(df: pd.DataFrame, P: Params, win_start: str, win_end: str = "19:00", offpeak_start: str = "23:30"):
    """Predbat-style, no hindsight: from the previous 7 days, charge overnight to leave room only
    for expected solar surplus, and keep enough after the export window for the evening."""
    local = df["local_time"]
    plan_day = (local + pd.Timedelta(minutes=30)).dt.date  # 23:30 belongs to the next day's plan
    L, S = df["load_kwh"].fillna(0), df["solar_kwh"].fillna(0)
    peak = ~df["is_offpeak"]
    deficit = (L - S).clip(lower=0).where(peak, 0)
    surplus = (S - L).clip(lower=0).where(peak, 0)
    after = _window(local, win_end, offpeak_start)
    evening = (L - S).clip(lower=0).where(after, 0)
    by = pd.DataFrame({"need": deficit, "room": surplus, "eve": evening, "d": plan_day}).groupby("d").sum()
    hist = by.rolling(7, min_periods=2).mean().shift(1)  # only days before
    # Leave room for tomorrow's solar only when storing solar beats buying cheap grid energy:
    # i.e. when daytime export pays less than the cheap import rate after battery losses.
    rates = pd.DataFrame({"d": plan_day, "cheap": df["import_rate_p"].where(df["is_offpeak"]),
                          "exp": df["export_rate_p"].where(peak & ~_window(local, win_start, win_end))}).groupby("d")
    worth_room = (rates["exp"].mean() < rates["cheap"].mean() / (P.ec * P.ed)).reindex(hist.index).fillna(False)
    target = (P.cap - hist["room"] * P.ec).where(worth_room, P.cap).clip(lower=P.lo, upper=P.cap).fillna(P.cap)
    floor = (P.lo + hist["eve"] * 1.15 / P.ed).clip(lower=P.lo, upper=P.cap).fillna(P.cap * 0.4)
    return plan_day.map(target).values.astype(float), plan_day.map(floor).values.astype(float)


def analysis_period(cfg: dict) -> Period:
    """The last `rolling_days` days up to yesterday, or the fixed start/end if rolling_days = 0."""
    a, tz = cfg["analysis"], cfg["site"]["timezone"]
    n = int(a.get("rolling_days") or 0)
    if n:
        end = (pd.Timestamp.now(tz=tz) - pd.Timedelta(days=1)).date()
        return Period(end - pd.Timedelta(days=n - 1), end, tz)
    return Period(date.fromisoformat(a["start"]), date.fromisoformat(a["end"]), tz)


def load_axle(path) -> pd.DataFrame:
    """Axle VPP events as copied from the Axle app (data/axle_events.csv): date,start,end,earned_gbp."""
    if not path.exists():
        return pd.DataFrame(columns=["date", "start", "end", "earned_gbp"])
    ev = pd.read_csv(path, dtype={"date": str, "start": str, "end": str})
    ev["earned_gbp"] = ev["earned_gbp"].astype(float)
    return ev.sort_values(["date", "start"]).reset_index(drop=True)


def axle_masks(ev: pd.DataFrame, local: pd.Series) -> list[np.ndarray]:
    d = local.dt.strftime("%Y-%m-%d").values
    hm = local.dt.strftime("%H:%M").values
    return [(d == r.date) & (hm >= r.start) & (hm < r.end) for r in ev.itertuples()]


def analyse(cfg: dict, secrets, allow_fetch: bool) -> dict | None:
    a = cfg["analysis"]
    tz = cfg["site"]["timezone"]
    period = analysis_period(cfg)
    slots = period.slots()
    print(f"\n=== Battery & tariff: {period.start} to {period.end} ===")
    oc = pipeline.octopus_frame(cfg, secrets, period, slots, allow_fetch)
    ge = inverters.frame(cfg, secrets, slots)
    try:
        wx = to_slots(open_meteo(secrets["LAT"], secrets["LON"], period, allow_fetch), slots)[["ghi_wm2", "sunshine_h"]]
    except (FetchError, KeyError):
        wx = pd.DataFrame({"ghi_wm2": np.nan, "sunshine_h": np.nan}, index=slots)
    df = pd.concat([oc, ge, wx], axis=1)
    # brands that only report totals: work out the detailed flows from totals + meter
    df[inverters.TOTALS + inverters.FLOWS] = inverters.derive_flows(df[inverters.TOTALS + inverters.FLOWS], df["import_kwh"], df["export_kwh"])
    # Household load from the meter's energy balance, not GivEnergy's own load figure: the EV
    # charger is outside what GivEnergy measures (~8 kWh a night was missing in testing).
    batt_net = (df["batt_home"] + df["batt_grid"]) - (df["pv_batt"] + df["grid_batt"])
    df["load_ge_kwh"] = df["load_kwh"]
    df["load_kwh"] = (df["import_kwh"] - df["export_kwh"] + df["solar_kwh"] + batt_net).clip(lower=0)
    local = df["local_time"]
    day = local.dt.date

    # standing charge, p/day
    try:
        o = Octopus(secrets["OCTOPUS_API_KEY"], allow_fetch)
        sc = o.standing_charge_by_day(o.account(secrets["OCTOPUS_ACCOUNT"]), secrets["IMPORT_MPAN"], period)
    except FetchError as e:
        print(f"  ! standing charge lookup failed ({e})")
        sc = pd.Series(np.nan, index=pd.Index(period.local_dates()))

    # a day counts once its load and meter readings are complete
    ok_slot = df["load_kwh"].notna() & df["import_kwh"].notna() & df["export_kwh"].notna()
    day_ok = ok_slot.groupby(day).all()
    known_days = [d for d, v in day_ok.items() if v]
    nk = len(known_days)
    print(f"  {nk} of {period.days} days have complete load and meter data")
    if nk == 0:
        return {"period": [str(period.start), str(period.end)], "days": period.days, "known_days": 0}
    known = day.isin(known_days).values

    P = Params(cfg, float(df["soc_pct"].dropna().iloc[0]) if df["soc_pct"].notna().any() else 50.0)
    L = df["load_kwh"].fillna(0).values
    S = df["solar_kwh"].fillna(0).values
    ir, er = df["import_rate_p"].values, df["export_rate_p"].values
    off = df["is_offpeak"].values.astype(bool)
    b, st = cfg["battery"], cfg["strategy"]
    month = local.dt.strftime("%Y-%m").values

    def cost(imp, exp):
        return imp * ir - exp * er

    runs = {}
    runs["actual"] = (df["import_kwh"].fillna(0).values, df["export_kwh"].fillna(0).values, df["soc_pct"].values / 100 * P.cap)
    full = np.full(len(df), P.cap)
    # What the system actually did, month by month (settings changed through the year):
    # overnight target = typical charge at 05:30; forced export = typical battery-to-grid in the
    # late afternoon, down to the typical charge at 19:00, from the usual start time.
    hhmm = local.dt.strftime("%H:%M")
    socs = df["soc_pct"]
    eve = _window(local, "15:00", "19:00")
    inferred = {}
    for m in sorted(set(month)):
        mm = month == m
        t05 = socs[mm & (hhmm == "05:30").values].median()
        bg = df["batt_grid"][mm & eve]
        per_day = bg.sum() / max(1, mm.sum() / 48)
        starts = hhmm[mm & eve & (df["batt_grid"] > 0.3).values]
        active = per_day > 1.0 and len(starts) > 0
        f19 = socs[mm & (hhmm == "19:00").values].median()
        inferred[m] = {"target": int(round(min(100, max(10, t05 if pd.notna(t05) else b.get("current_charge_target_pct", 80))))),
                       "floor": int(round(max(4, f19))) if active and pd.notna(f19) else 100,
                       "start": starts.value_counts().idxmax() if active else None,
                       "export_kwh_day": round(float(per_day), 1)}
    tgt_now = np.array([P.cap * inferred[m]["target"] / 100 for m in month])
    flo_now = np.array([P.cap * inferred[m]["floor"] / 100 for m in month])
    hm = (local.dt.hour * 60 + local.dt.minute).values
    st_min = np.array([int(inferred[m]["start"][:2]) * 60 + int(inferred[m]["start"][3:]) if inferred[m]["start"] else 24 * 60 for m in month])
    win_now = (hm >= st_min) & (hm < 19 * 60)
    runs["replay"] = simulate(L, S, off, win_now, tgt_now, flo_now, P)
    # only the overnight target raised to 100%, everything else as now: isolates that change
    runs["target_only"] = simulate(L, S, off, win_now, full, flo_now, P)

    win = _window(local, *st["export_window"])
    grid_costs = {}
    for T in st["charge_targets"]:
        for F in st["export_floors"]:
            imp, exp, _ = simulate(L, S, off, win, np.full(len(df), P.cap * T / 100), np.full(len(df), P.cap * F / 100), P)
            grid_costs[(T, F)] = pd.Series(cost(imp, exp) * known).groupby(month).sum()
    gc = pd.DataFrame(grid_costs)
    best_cols = gc.idxmin(axis=1)
    fixed_month = {m: {"target": int(c[0]), "floor": int(c[1]), "cost_p": float(gc.loc[m, c])} for m, c in best_cols.items()}
    year_best = gc.sum().idxmin()
    # run the month-by-month best settings as one continuous simulation
    tgt_m = np.array([P.cap * fixed_month[m]["target"] / 100 for m in month])
    flo_m = np.array([P.cap * fixed_month[m]["floor"] / 100 for m in month])
    runs["fixed"] = simulate(L, S, off, win, tgt_m, flo_m, P)

    tgt_d, flo_d = _dynamic_settings(df, P, *st["export_window"], cfg["tariff"]["offpeak_start"])
    runs["dynamic"] = simulate(L, S, off, win, tgt_d, flo_d, P)
    print("  optimising (perfect hindsight)…")
    runs["optimum"] = optimise(L, S, ir, er, P)

    # ---- your settings now, and the seasonal recommendation ----
    n = len(df)
    cur_t, cur_f = b.get("current_charge_target_pct", 100), b.get("forced_export_floor_pct", 100)
    cur_start, cur_end = b.get("forced_export_start", "16:30"), b.get("forced_export_end", "19:00")
    tgt_c, flo_c = np.full(n, P.cap * cur_t / 100), np.full(n, P.cap * cur_f / 100)
    cur_chg_end = b.get("current_charge_end", "05:30")
    chg_now = off & ~_window(local, cur_chg_end, "05:30") if cur_chg_end != "05:30" else off
    runs["current"] = simulate(L, S, off, _window(local, cur_start, cur_end), tgt_c, flo_c, P, chg_now)
    runs["charge0530"] = simulate(L, S, off, _window(local, cur_start, cur_end), tgt_c, flo_c, P)  # charge to 05:30
    runs["start16"] = simulate(L, S, off, win, tgt_c, flo_c, P)  # and export from 16:00
    summer = np.isin(local.dt.month.values, st.get("summer_months", [4, 5, 6, 7, 8, 9]))
    seasonal_options, best = [], None
    for WF in st.get("winter_floors", [cur_f]):
        for F in st.get("summer_floors", [20, 30, 40]):
            flo_s = np.where(summer, P.cap * F / 100, P.cap * WF / 100)
            r_ = simulate(L, S, off, win, full, flo_s, P)
            c_ = float((cost(*r_[:2]) * known).sum()) / 100
            seasonal_options.append({"winter_floor": WF, "summer_floor": F, "energy_gbp": c_})
            if best is None or c_ < best[2]:
                best = (WF, F, c_, r_, flo_s)
    # keep the household's own winter floor (e.g. kept for evening use) if within £10 a year of the best
    k_ = 365 / max(1, int(known.sum() / 48))
    mine = [o for o in seasonal_options if o["winter_floor"] == cur_f]
    if mine:
        m_best = min(mine, key=lambda o: o["energy_gbp"])
        if (m_best["energy_gbp"] - best[2]) * k_ < 10:
            WF, F = cur_f, m_best["summer_floor"]
            flo_s = np.where(summer, P.cap * F / 100, P.cap * WF / 100)
            best = (WF, F, m_best["energy_gbp"], simulate(L, S, off, win, full, flo_s, P), flo_s)
    wf, summer_floor, flo_seas = best[0], best[1], best[4]
    runs["seasonal"] = best[3]

    # ---- Axle VPP events (from the Axle app's event list) ----
    from .config import DATA
    ev_all = load_axle(DATA / "axle_events.csv") if cfg.get("vpp", {}).get("provider") == "axle" else load_axle(DATA / "_none_")
    in_p = ev_all["date"].between(str(period.start), str(period.end))
    ev = ev_all[in_p].reset_index(drop=True)
    masks = axle_masks(ev, local)
    batt_out = (df["batt_home"] + df["batt_grid"]).fillna(0).values
    # Variant of the seasonal settings that keeps enough in the battery for an announced event:
    # on event days the forced-export floor is raised to cover what the event actually drew.
    flo_axle = flo_seas.copy()
    day_arr = day.values
    for r, mk in zip(ev.itertuples(), masks):
        if not mk.any():
            continue
        need = batt_out[mk].sum()
        reserve = min(P.cap, P.lo + need / P.ed * 1.1)
        dmask = (day_arr == pd.Timestamp(r.date).date())
        flo_axle[dmask] = np.maximum(flo_axle[dmask], reserve)
    runs["seasonal_axle"] = simulate(L, S, off, win, full, flo_axle, P)
    axle_rows = []
    for r, mk in zip(ev.itertuples(), masks):
        if not mk.any():
            continue
        i0 = int(np.argmax(mk))
        imp_e, exp_e = df["import_kwh"].values[mk], df["export_kwh"].values[mk]
        need = float(batt_out[mk].sum())
        fixed_soc = float(runs["seasonal"][2][i0])
        axle_rows.append({
            "date": r.date, "start": r.start, "end": r.end, "earned": float(r.earned_gbp),
            "export_kwh": float(np.nansum(exp_e)), "import_kwh": float(np.nansum(imp_e)),
            "batt_kwh": need, "grid_batt_kwh": float(df["grid_batt"].fillna(0).values[mk].sum()),
            "flux_gbp": float(np.nansum(exp_e * er[mk])) / 100,
            "soc_start": _f(df["soc_pct"].values[i0]), "soc_end": _f(df["soc_pct"].values[np.where(mk)[0][-1]]),
            "fixed_soc_start": fixed_soc / P.cap * 100,
            "at_risk": bool(need > 0.3 and fixed_soc - P.lo < need * 0.9),
        })
        net = axle_rows[-1]["export_kwh"] - axle_rows[-1]["import_kwh"]
        axle_rows[-1]["type"] = "export" if net > 0.3 else ("import" if axle_rows[-1]["grid_batt_kwh"] > 0.3 or net < -0.3 else "none")

    k365 = 365 / nk
    sc_known = float(sc[sc.index.isin(known_days)].fillna(sc.mean()).sum()) / 100 if sc.notna().any() else 0.0
    res = {}
    for name, (imp, exp, soc) in runs.items():
        c = cost(imp, exp) * known
        res[name] = {"energy_gbp": float(c.sum()) / 100, "import_kwh": float((imp * known).sum()),
                     "export_kwh": float((exp * known).sum()),
                     "peak_import_kwh": float((imp * known * ~off).sum()),
                     "import_gbp": float((imp * ir * known).sum()) / 100, "export_gbp": float((exp * er * known).sum()) / 100}
        res[name]["bill_gbp"] = res[name]["energy_gbp"] + sc_known
        res[name]["annual_bill_gbp"] = res[name]["bill_gbp"] * k365
    nosys = float((L * ir * known).sum()) / 100 + sc_known
    for r in res.values():
        r["saving_vs_none_annual"] = (nosys - r["bill_gbp"]) * k365
        r["reduction_vs_uk"] = (a["uk_average_bill_gbp"] - r["annual_bill_gbp"]) / a["uk_average_bill_gbp"]

    # monthly table
    mon = pd.DataFrame({n: pd.Series(cost(*runs[n][:2]) * known).groupby(month).sum() / 100 for n in runs})
    kd = pd.Series(known).groupby(month).sum() / 48
    monthly = [{"month": m, "days": round(float(kd[m]), 1), **{n: float(mon.loc[m, n]) for n in runs},
                "target": fixed_month[m]["target"], "floor": fixed_month[m]["floor"],
                "load": float((L * known)[month == m].sum()), "solar": float((S * known)[month == m].sum())}
               for m in mon.index if kd[m] > 0]

    # diagnostics on the actual data
    hh = local.dt.strftime("%H:%M").values
    imp_a = runs["actual"][0]
    peak_imp = pd.DataFrame({"m": month, "h": hh, "v": imp_a * ~off * known})
    heat = peak_imp.groupby(["m", "h"])["v"].sum().unstack(fill_value=0)
    heat = heat.div(kd.reindex(heat.index).replace(0, np.nan), axis=0)  # kWh per day
    soc_a = df["soc_pct"]
    after_0530 = _window(local, "05:30", "23:30")
    empty_slot = (soc_a <= b.get("min_soc_pct", 4) + 2) & after_0530
    first_empty = empty_slot.groupby(day).idxmax().where(empty_slot.groupby(day).any())
    empty_times = [local[t].strftime("%H:%M") for d, t in first_empty.items() if pd.notna(t) and d in known_days]
    soc_0530 = soc_a[(hh == "05:30") & known]

    # daily
    dd = pd.DataFrame({n: cost(*runs[n][:2]) / 100 for n in runs}, index=df.index)
    dd["d"] = day
    daily = dd.groupby("d").sum()
    daily = daily[daily.index.isin(known_days)]

    rep, act = res["replay"], res["actual"]
    calib = (rep["energy_gbp"] - act["energy_gbp"]) / abs(act["energy_gbp"]) if act["energy_gbp"] else 0.0
    summary = {
        "period": [str(period.start), str(period.end)], "days": period.days, "known_days": nk, "annual_k": k365,
        "standing_gbp": sc_known, "no_system_bill_gbp": nosys, "no_system_annual_gbp": nosys * k365,
        "results": res, "calibration": calib,
        "fixed_by_month": fixed_month, "year_best": {"target": int(year_best[0]), "floor": int(year_best[1]),
                                                    "annual_gbp": float(gc[year_best].sum()) / 100 * k365 + sc_known * k365},
        "monthly": monthly,
        "heat": {"months": list(heat.index), "hours": list(heat.columns),
                 "values": [[round(float(v), 3) for v in row] for row in heat.values]},
        "empty_days": len(empty_times), "empty_times": empty_times,
        "soc_0530_mean": float(soc_0530.mean()) if len(soc_0530) else None,
        "current": {"target": b.get("current_charge_target_pct", 80), "floor": b.get("forced_export_floor_pct"),
                    "window": [b.get("forced_export_start"), b.get("forced_export_end")]},
        "inferred": inferred,
        "battery": {"capacity_kwh": P.cap, "round_trip_eff": b["round_trip_eff"], "max_charge_kw": b.get("max_charge_kw"),
                    "max_discharge_kw": b.get("max_discharge_kw"), "export_kw": b.get("forced_export_max_kw"),
                    "min_soc_pct": b.get("min_soc_pct", 4)},
        "overrides": [{k: o.get(k, "") for k in ("from", "to", "cheap", "peak", "source")}
                      for o in cfg["tariff"].get("import_overrides", [])],
        "providers": {"inverter": cfg.get("inverter", {}).get("provider"), "vpp": cfg.get("vpp", {}).get("provider")},
        "now": {"target": cur_t, "floor": cur_f, "start": cur_start, "end": cur_end, "charge_end": cur_chg_end},
        "rate_sources": df.groupby(local.dt.strftime("%Y-%m"))["import_rate_src"].agg(lambda x: x.value_counts().idxmax()).to_dict(),
        "rates_by_month": {m: {"cheap": round(float(g["import_rate_p"][g["is_offpeak"]].mean()), 2),
                               "peak": round(float(g["import_rate_p"][~g["is_offpeak"]].mean()), 2),
                               "export_peak": round(float(g["export_rate_p"][_window(g["local_time"], *st["export_window"])].mean()), 2),
                               "export_day": round(float(g["export_rate_p"][_window(g["local_time"], "09:00", st["export_window"][0])].mean()), 2)}
                           for m, g in df.groupby(local.dt.strftime("%Y-%m"))},
        "seasonal": {"winter_floor": wf, "summer_floor": summer_floor, "summer_months": list(st.get("summer_months", [])),
                     "options": seasonal_options, "window": st["export_window"]},
        "recent": _recent_check(df, local, known),
        "axle": {
            "events": axle_rows,
            "all_events": len(ev_all), "all_earned": float(ev_all["earned_gbp"].sum()),
            "first": ev_all["date"].min() if len(ev_all) else None, "last": ev_all["date"].max() if len(ev_all) else None,
            "earned_in_period": float(ev["earned_gbp"].sum()),
            "at_risk_events": sum(r["at_risk"] for r in axle_rows),
            "at_risk_gbp": float(sum(r["earned"] for r in axle_rows if r["at_risk"])),
            "reserve_cost_gbp": float(((cost(*runs["seasonal_axle"][:2]) - cost(*runs["seasonal"][:2])) * known).sum()) / 100,
        },
        "predbat": {"saving": a["predbat_median_saving_gbp"], "reduction": a["predbat_median_reduction"],
                    "uk_bill": a["uk_average_bill_gbp"]},
        "daily": {"date": [d.isoformat() for d in daily.index], **{n: [round(float(v), 3) for v in daily[n]] for n in runs}},
        "slots": {
            "t": local.dt.strftime("%Y-%m-%d %H:%M").tolist(),
            "load": _r(L * 2), "solar": _r(S * 2),
            "imp": _r(runs["actual"][0] * 2), "exp": _r(runs["actual"][1] * 2),
            "soc": _r(soc_a.values, 1), "soc_src": df["soc_source"].tolist(),
            "imp_opt": _r(runs["optimum"][0] * 2), "exp_opt": _r(runs["optimum"][1] * 2),
            "soc_opt": _r(runs["optimum"][2] / P.cap * 100, 1),
            "soc_dyn": _r(runs["dynamic"][2] / P.cap * 100, 1),
            "ir": _r(ir, 2), "er": _r(er, 2), "ghi": _r(df["ghi_wm2"].values, 0), "known": known.tolist(),
        },
    }
    _print(summary)
    return summary


def _recent_check(df, local, known, days: int = 14) -> dict:
    """Battery level at 05:30 over the last `days` complete days: is the overnight charge reaching 100%?"""
    hh = local.dt.strftime("%H:%M")
    sel = (hh == "05:30").values & known
    v = df["soc_pct"].values[sel][-days:]
    d = local[sel].dt.date.values[-days:]
    src = df["soc_source"].values[sel][-days:]
    v = [None if np.isnan(x) else round(float(x), 1) for x in v]
    vals = [x for x in v if x is not None]
    return {"dates": [x.isoformat() for x in d], "soc_0530": v, "source": list(src),
            "median": float(np.median(vals)) if vals else None,
            "days_below_97": sum(x < 97 for x in vals), "n": len(vals)}


def _f(v):
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)


def _r(a, nd=2):
    return [None if (v is None or (isinstance(v, float) and math.isnan(v))) else round(float(v), nd) for v in np.asarray(a, dtype=float)]


def _print(s: dict) -> None:
    r, k = s["results"], s["annual_k"]
    print(f"  model check: replaying your current settings gives {s['calibration']:+.1%} vs your actual energy cost")
    print(f"  {'strategy':10s} {'energy £':>9s} {'bill £/yr':>10s} {'saving vs no system':>20s}")
    for n in ("actual", "replay", "current", "charge0530", "start16", "seasonal", "seasonal_axle", "fixed", "dynamic", "optimum"):
        print(f"  {n:10s} {r[n]['energy_gbp']:9.2f} {r[n]['annual_bill_gbp']:10.0f} {r[n]['saving_vs_none_annual']:20.0f}")
    print(f"  best single year-round setting: charge to {s['year_best']['target']}%, export floor {s['year_best']['floor']}%")
    ax = s.get("axle") or {}
    if ax.get("events"):
        print(f"  Axle: {len(ax['events'])} events in period, earned £{ax['earned_in_period']:.2f}; "
              f"{ax['at_risk_events']} (£{ax['at_risk_gbp']:.2f}) at risk under the recommended settings; "
              f"keeping a reserve on event days costs £{ax['reserve_cost_gbp']:.2f}")
