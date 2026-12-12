"""Fetch/merge all sources onto a UTC half-hour grid, run the model, report."""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import model
from .config import OUTPUT, Period, Secrets
from . import inverters
from .http import FetchError
from .octopus import Octopus, tariff_frame
from .weather import load_wind

SECTORS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def warn(msg: str) -> None:
    print(f"  ! {msg}")


# ---------------------------------------------------------------- assemble
def octopus_frame(cfg, secrets: Secrets, period: Period, slots, allow_fetch) -> pd.DataFrame:
    secrets.require("OCTOPUS_API_KEY", "OCTOPUS_ACCOUNT", "IMPORT_MPAN", "IMPORT_SERIAL", "EXPORT_MPAN")
    if not secrets.get("EXPORT_SERIAL"):  # import and export normally share one smart meter
        secrets["EXPORT_SERIAL"] = secrets["IMPORT_SERIAL"]
    oc = Octopus(secrets["OCTOPUS_API_KEY"], allow_fetch)
    df = tariff_frame(slots, cfg)
    df["import_kwh"] = oc.consumption("import", secrets["IMPORT_MPAN"], secrets["IMPORT_SERIAL"], period).reindex(slots)
    df["export_kwh"] = oc.consumption("export", secrets["EXPORT_MPAN"], secrets["EXPORT_SERIAL"], period).reindex(slots)

    api_imp = api_exp = pd.Series(np.nan, index=slots)
    df.attrs["tariff_codes"] = []
    if cfg["tariff"]["use_api_rates"]:
        try:
            acct = oc.account(secrets["OCTOPUS_ACCOUNT"])
            api_imp, ci = oc.rates_for_slots(acct, secrets["IMPORT_MPAN"], period, slots)
            api_exp, ce = oc.rates_for_slots(acct, secrets["EXPORT_MPAN"], period, slots)
            df.attrs["tariff_codes"] = ci + ce
        except FetchError as e:
            warn(f"tariff lookup failed, using config fallback rates ({e})")
    df["import_rate_src"] = np.where(api_imp.notna(), "api", "config")
    # import rates from bills/assumptions for periods the API doesn't publish
    for ov in cfg["tariff"].get("import_overrides", []):
        day = df["local_time"].dt.strftime("%Y-%m-%d")
        rng = (day >= ov["from"]) & ((day < ov["to"]) if ov.get("to") else True) & api_imp.isna()
        api_imp = api_imp.mask(rng, np.where(df["is_offpeak"], ov["cheap"], ov["peak"]))
        df.loc[rng, "import_rate_src"] = "assumed" if ov.get("source", "").startswith("assumed") else "bill"
    df["export_rate_src"] = np.where(api_exp.notna(), "api", "config")
    df["import_rate_p"] = api_imp.fillna(df["fallback_import_p"])
    df["export_rate_p"] = api_exp.fillna(df["fallback_export_p"])
    day = df["local_time"].dt.date
    df["peak_import_rate_p"] = df.groupby(day)["import_rate_p"].transform("max")
    df["cheap_import_rate_p"] = df.groupby(day)["import_rate_p"].transform("min")

    # inferred EV smart-charge dispatches: peak-window slots with very high import are cheap
    thr = cfg["tariff"].get("dispatch_threshold_kwh") or 0
    df["dispatch_inferred"] = (~df["is_offpeak"]) & (df["import_kwh"] > thr) if thr > 0 else False
    d = df["dispatch_inferred"]
    df.loc[d, "is_offpeak"] = True
    df.loc[d, "import_rate_p"] = df.loc[d, "cheap_import_rate_p"]
    df.attrs["dispatch"] = (int(d.sum()), float(df.loc[d, "import_kwh"].sum()), thr)
    return df.drop(columns=["fallback_import_p", "fallback_export_p"])


def surplus_days(oc: pd.DataFrame, wx: pd.DataFrame, cfg: dict) -> set:
    """Local dates with any slot where turbine output could exceed import, at the highest
    speed_factor in the sensitivity table. Only these days need battery SOC."""
    f = max(cfg["sensitivity"]["speed_factors"] + [cfg["turbine"]["speed_factor"]])
    net = model.turbine(wx, cfg["turbine"], f)["turbine_net_kwh"]
    surplus = net > oc["import_kwh"].fillna(0)
    return set(oc.loc[surplus, "local_time"].dt.date)


def givenergy_frame(cfg, secrets: Secrets, period: Period, slots) -> pd.DataFrame:
    """Solar, SOC and flows for the turbine tab, from cache/files (fetching happens before)."""
    g = inverters.frame(cfg, secrets, slots)
    src = g["soc_source"]
    days = pd.Series(slots.tz_convert(cfg["site"]["timezone"]).date, index=slots)
    per_day = pd.DataFrame({"d": days, "m": src == "measured", "r": src == "rebuilt"}).groupby("d").any()
    nm, nr = int(per_day["m"].sum()), int((per_day["r"] & ~per_day["m"]).sum())
    g.attrs["givenergy"] = (f"battery charge measured on {nm} days, rebuilt from energy flows on "
                            f"{nr} more, missing on {len(per_day) - nm - nr}; "
                            f"solar known for {int(days[g['solar_kwh'].notna()].nunique())}/{period.days} days")
    return g


def assemble(cfg, secrets, period: Period, allow_fetch: bool, extra_periods: list | None = None) -> pd.DataFrame:
    slots = period.slots()
    print("Octopus…")
    oc = octopus_frame(cfg, secrets, period, slots, allow_fetch)
    print("Wind…")
    wx = load_wind(cfg, secrets, period, slots, allow_fetch)
    print("GivEnergy…")
    st = inverters.get(cfg, secrets, allow_fetch).fetch([period] + (extra_periods or []), surplus_days(oc, wx, cfg))
    ge = givenergy_frame(cfg, secrets, period, slots)
    df = pd.concat([oc, ge, wx], axis=1)
    df.attrs.update(oc.attrs)
    df.attrs.update(ge.attrs)
    if st.get("todo"):
        df.attrs["givenergy"] += f"; {st['todo']} battery/inverter fetches still to do — rerun later to continue"
    return df


# ---------------------------------------------------------------- analyse
def run_model(df: pd.DataFrame, cfg: dict, speed_factor: float) -> pd.DataFrame:
    tb = model.turbine(df, cfg["turbine"], speed_factor)
    val = model.value(df, tb["turbine_net_kwh"], cfg)
    return pd.concat([tb, val], axis=1)


def sector(deg: pd.Series) -> pd.Series:
    return pd.Series(np.array(SECTORS)[((deg + 22.5) % 360 // 45).fillna(0).astype(int)],
                     index=deg.index).where(deg.notna())


def totals(m: pd.DataFrame) -> dict:
    s = m.sum(numeric_only=True)
    return {"gross": s["turbine_gross_kwh"], "net": s["turbine_net_kwh"],
            "base_gbp": s["value_base_p"] / 100, "real_gbp": s["value_real_p"] / 100,
            "upper_gbp": s["value_upper_p"] / 100}


def report(df: pd.DataFrame, m: pd.DataFrame, cfg: dict, period: Period) -> None:
    full = pd.concat([df, m], axis=1)
    local = full["local_time"]
    t = cfg["turbine"]
    print(f"\n=== Roof turbine model: {period.start} to {period.end} ({period.days} days, "
          f"{len(full)} half-hours) ===")
    print(f"Hub {t['hub_height_m']} m, speed_factor {t['speed_factor']}, A {t['rotor_area_m2']} m², "
          f"Cp {t['cp']}, rated {t['rated_w']:.0f} W, derate {t['energy_derate']}, standby {t['standby_w']} W")

    # data coverage
    cov = {
        "import kWh": full["import_kwh"].notna().mean(), "export kWh": full["export_kwh"].notna().mean(),
        "battery SOC": full["soc_pct"].notna().mean(), "wind": full["v10"].notna().mean(),
        "import rate from API": (full["import_rate_src"] == "api").mean(),
        "export rate from API": (full["export_rate_src"] == "api").mean(),
    }
    print("\nData coverage: " + ", ".join(f"{k} {v:.0%}" for k, v in cov.items()))
    if df.attrs.get("tariff_codes"):
        print("Tariffs: " + ", ".join(sorted(set(df.attrs["tariff_codes"]))))
    n_d, kwh_d, thr = df.attrs.get("dispatch", (0, 0.0, 0))
    if thr:
        print(f"Inferred EV smart-charge dispatches (peak-window import > {thr} kWh/half-hour, "
              f"billed cheap): {n_d} half-hours, {kwh_d:.0f} kWh")
    if df.attrs.get("givenergy"):
        print("GivEnergy: " + df.attrs["givenergy"])
    sur = m["turbine_net_kwh"] > full["import_kwh"].fillna(0)
    if sur.any():
        print(f"Surplus half-hours with SOC known: {full.loc[sur, 'soc_pct'].notna().mean():.0%} "
              "(unknown SOC is treated as full, so the upper bound is understated until complete)")

    # wind by month
    month = local.dt.strftime("%Y-%m")
    bym = full.groupby(month).agg(hub_ms=("v_hub", "mean"), v10_ms=("v10", "mean"),
                                  alpha=("alpha", "mean"), turbine_kwh=("turbine_net_kwh", "sum"))
    print("\nBy month (local):")
    print(bym.round(2).to_string())

    sec = sector(full["dir10"])
    bys = full.groupby(sec).agg(hub_ms=("v_hub", "mean"), hours=("v_hub", "size"),
                                turbine_kwh=("turbine_net_kwh", "sum")).reindex(SECTORS)
    bys[["hours", "turbine_kwh"]] = bys[["hours", "turbine_kwh"]].fillna(0)
    bys["hours"] = bys["hours"] / 2
    bys["share_of_kwh"] = (bys["turbine_kwh"] / full["turbine_net_kwh"].sum()).map("{:.0%}".format)
    print("\nBy wind direction (10 m, from):")
    print(bys.round(2).to_string())

    s = full.sum(numeric_only=True)
    standby_kwh = s["turbine_gross_kwh"] - s["turbine_net_kwh"]
    print("\nEnergy (kWh):")
    print(f"  turbine gross (after derate)   {s['turbine_gross_kwh']:9.1f}")
    print(f"  standby draw                   {-standby_kwh:9.1f}")
    print(f"  turbine net                    {s['turbine_net_kwh']:9.1f}")
    print("  Base case split of positive output:")
    print(f"    peak-rate import displaced   {s['displaced_peak_kwh']:9.1f}   £{s['value_displaced_peak_p']/100:7.2f}")
    print(f"    cheap import displaced       {s['displaced_cheap_kwh']:9.1f}   £{s['value_displaced_cheap_p']/100:7.2f}")
    print(f"    exported                     {s['exported_kwh']:9.1f}   £{s['value_exported_p']/100:7.2f}")
    print(f"    curtailed                    {s['curtailed_kwh']:9.1f}   £   0.00")
    print(f"  standby cost                                 £{-s['standby_cost_p']/100:7.2f}")
    b = cfg["battery"]
    print(f"  Battery cases ({b['capacity_kwh']} kWh, stored only below {b['soc_full_pct']}% and "
          f"within headroom, {b['round_trip_eff']:.0%} round trip), surplus instead:")
    print(f"    stored                       {s['ub_stored_kwh']:9.1f}")
    print(f"      realistic: force-exported above the floor (16:30-19:00) {s['real_stored_to_export_kwh']:5.1f}")
    print(f"      realistic: later displaces same-day peak import {s['real_stored_to_peak_kwh']:7.1f}")
    print(f"      realistic: only offsets cheap overnight charging {s['real_stored_to_cheap_kwh']:6.1f}")
    print(f"    exported                     {s['ub_exported_kwh']:9.1f}")
    print(f"    curtailed                    {s['ub_curtailed_kwh']:9.1f}")

    vals = {"base (surplus exported)": s["value_base_p"] / 100,
            "realistic battery": s["value_real_p"] / 100,
            "upper bound (stored = peak)": s["value_upper_p"] / 100}
    k = 365 / period.days
    print("\nValue over period, and implied annual (WINTER-ONLY EXTRAPOLATION "
          f"×{k:.2f}; winter is windier than summer, so this overstates a full year):")
    for name, v in vals.items():
        print(f"  {name:28s} £{v:8.2f}   ~£{v*k:6.0f}/yr")


def sensitivity(df: pd.DataFrame, cfg: dict, period: Period) -> pd.DataFrame:
    rows = []
    for f in cfg["sensitivity"]["speed_factors"]:
        tt = totals(run_model(df, cfg, f))
        rows.append({"speed_factor": f, "turbine_net_kwh": tt["net"], "base_gbp": tt["base_gbp"],
                     "realistic_gbp": tt["real_gbp"], "upper_gbp": tt["upper_gbp"],
                     "annual_realistic_gbp*": tt["real_gbp"] * 365 / period.days})
    tab = pd.DataFrame(rows).set_index("speed_factor")
    print("\nSensitivity to speed_factor (cube law — the key uncertainty):")
    print(tab.round(1).to_string())
    print("  * winter-only extrapolation")
    return tab


# ---------------------------------------------------------------- outputs
def write_outputs(df: pd.DataFrame, m: pd.DataFrame, period: Period) -> None:
    OUTPUT.mkdir(exist_ok=True)
    full = pd.concat([df, m], axis=1)
    full.index.name = "slot_start_utc"
    csv = OUTPUT / f"halfhourly_{period.start}_{period.end}.csv"
    full.to_csv(csv)
    print(f"\nCSV: {csv}")
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("Charts skipped: matplotlib not installed")
        return
    day = full["local_time"].dt.date
    daily = full.groupby(day).agg(turbine=("turbine_net_kwh", "sum"), solar=("solar_kwh", lambda x: x.sum(min_count=1)),
                                  peak_import=("import_kwh", lambda x: x[~full.loc[x.index, "is_offpeak"]].sum()),
                                  displaced=("displaced_peak_kwh", "sum"))
    daily.index = pd.to_datetime(daily.index)

    fig, ax = plt.subplots(figsize=(12, 4.5))
    ax.plot(daily.index, daily["solar"], label="Solar (measured)", color="#d4a017")
    ax.plot(daily.index, daily["turbine"], label="Turbine (modelled, net)", color="#2b6cb0")
    ax.set_ylabel("kWh per day")
    ax.set_title("Daily turbine vs solar generation")
    ax.legend(frameon=False)
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    p1 = OUTPUT / f"daily_turbine_vs_solar_{period.start}_{period.end}.png"
    fig.savefig(p1, dpi=130)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(12, 4.5))
    ax.plot(daily.index, daily["peak_import"], label="Peak-rate import (actual)", color="#999999")
    ax.plot(daily.index, daily["peak_import"] - daily["displaced"], label="With turbine", color="#c53030")
    ax.set_ylabel("kWh per day")
    ax.set_title("Peak-rate grid import before and after turbine")
    ax.legend(frameon=False)
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    p2 = OUTPUT / f"daily_peak_import_{period.start}_{period.end}.png"
    fig.savefig(p2, dpi=130)
    plt.close(fig)
    print(f"Charts: {p1.name}, {p2.name}")
