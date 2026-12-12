"""CLI.

  python -m home_energy probe [--date YYYY-MM-DD]  # one day from each API (default: yesterday)
  python -m home_energy run                        # everything, for the instance in HOME_ENERGY_DIR
  python -m home_energy run --no-fetch             # rerun from cache only
"""
from __future__ import annotations

import argparse
import sys
from datetime import date

import pandas as pd

from . import battery, pipeline, report
from .config import ROOT, Period, load_config, load_secrets
from .givenergy import GivEnergy, parse_points, to_half_hours
from .http import FetchError
from .octopus import Octopus
from .weather import open_meteo, to_slots

pd.set_option("display.width", 160)
pd.set_option("display.max_columns", 30)


def _period(cfg, args) -> Period:
    p = cfg["period"]
    return Period(date.fromisoformat(args.start or p["start"]), date.fromisoformat(args.end or p["end"]),
                  cfg["site"]["timezone"])


def probe(cfg, secrets, day: date) -> None:
    period = Period(day, day, cfg["site"]["timezone"])
    slots = period.slots()
    print(f"Probe for {day} — {len(slots)} half-hours, {slots[0]} to {slots[-1]} UTC\n")

    print("── Octopus ──")
    try:
        df = pipeline.octopus_frame(cfg, secrets, period, slots, True)
        print(f"tariff codes in force: {sorted(set(df.attrs['tariff_codes'])) or 'none found'}")
        print(f"import kWh: {df['import_kwh'].sum():.2f} over {df['import_kwh'].notna().sum()} slots; "
              f"export kWh: {df['export_kwh'].sum():.2f} over {df['export_kwh'].notna().sum()} slots")
        cols = ["local_time", "is_offpeak", "import_kwh", "export_kwh", "import_rate_p", "import_rate_src",
                "export_rate_p", "export_rate_src", "peak_import_rate_p"]
        print(df[cols].iloc[::4].to_string())
        print("distinct import rates:", sorted(df["import_rate_p"].round(3).unique()))
        print("distinct export rates:", sorted(df["export_rate_p"].round(3).unique()))
    except (FetchError, SystemExit) as e:
        print(f"  FAILED: {e}")

    print("\n── GivEnergy ──")
    try:
        secrets.require("GIVENERGY_TOKEN", "GIVENERGY_SERIALS")
        ge = GivEnergy.from_config(secrets["GIVENERGY_TOKEN"], cfg["givenergy"])
        print(f"budget: {ge.used_24h()} calls used today, {ge.remaining()} available "
              f"(limit {ge.daily_limit}, reserve {ge.reserve}); probe needs ~{len(secrets.serials)}")
        for i, serial in enumerate(secrets.serials, 1):
            before = ge.calls
            pts = ge.day_raw(serial, day, f"inv{i}")
            used = ge.calls - before
            print(f"inv{i}: {len(pts)} raw points ({used} call(s){'' if used else ', from cache'})")
            if not pts:
                continue
            first = pts[0]
            print(f"  raw keys: {list(first)}; power keys: "
                  f"{ {k: list(v) for k, v in (first.get('power') or {}).items() if isinstance(v, dict)} }")
            print(f"  first time string: {first.get('time')!r}")
            raw = parse_points(pts)
            print(f"  parsed span {raw.index.min()} → {raw.index.max()}, non-null per field: "
                  f"{raw.notna().sum().to_dict()}")
            print(raw.describe().loc[["mean", "min", "max"]].round(1).to_string())
            hh = to_half_hours(raw).reindex(slots)
            print("  30-min (every 2 h):")
            print(hh.iloc[::4].round(1).to_string())
        print("  Sign conventions to confirm: grid_w (+export/−import?), battery_w (+discharge/−charge?)")
        print(f"  GivEnergy calls this probe: {ge.calls}; {ge.remaining()} left in budget")
    except (FetchError, SystemExit) as e:
        print(f"  FAILED: {e}")

    print("\n── Open-Meteo ──")
    try:
        secrets.require("LAT", "LON")
        hourly = open_meteo(secrets["LAT"], secrets["LON"], period)
        wx = to_slots(hourly, slots)
        print(f"{len(hourly)} hourly rows fetched; 30-min (every 2 h):")
        print(wx.iloc[::4].round(2).to_string())
        print(f"day mean: v10 {wx['v10'].mean():.2f} m/s, v100 {wx['v100'].mean():.2f} m/s")
    except (FetchError, SystemExit) as e:
        print(f"  FAILED: {e}")


def run(cfg, secrets, period: Period, allow_fetch: bool) -> None:
    year = battery.analysis_period(cfg)
    df = pipeline.assemble(cfg, secrets, period, allow_fetch, extra_periods=[year])
    m = pipeline.run_model(df, cfg, cfg["turbine"]["speed_factor"])
    pipeline.report(df, m, cfg, period)
    sens = pipeline.sensitivity(df, cfg, period)
    pipeline.write_outputs(df, m, period)
    try:
        batt = battery.analyse(cfg, secrets, allow_fetch)
    except FetchError as e:
        print(f"Battery & tariff tab skipped: {e}")
        batt = None
    print(f"Report: {report.build(df, m, cfg, period, sens, batt)}")
    print("\nLimitations: hourly reanalysis wind under-represents gusts (cube law); "
          "battery room uses the actual SOC each half-hour and does not re-simulate the battery with "
          "the turbine's extra charge; Axle VPP and EV behaviour enter only through the measured "
          "import/export and SOC.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="home_energy", description="Home energy: roof turbine value, battery & tariff analysis, Axle event guard")
    ap.add_argument("--config", default=None, help="settings overlay (default: <instance>/config.toml)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("probe", help="fetch one day from each API and show parsed fields")
    p.add_argument("--date", default=None, help="day to fetch, YYYY-MM-DD (default: yesterday)")
    r = sub.add_parser("run", help="run the full period")
    r.add_argument("--start")
    r.add_argument("--end")
    r.add_argument("--no-fetch", action="store_true", help="use cached data only")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    secrets = load_secrets()
    try:
        if args.cmd == "probe":
            from datetime import timedelta
            probe(cfg, secrets, date.fromisoformat(args.date) if args.date else date.today() - timedelta(days=1))
        else:
            run(cfg, secrets, _period(cfg, args), not args.no_fetch)
    except FetchError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
