"""GivEnergy data for both tabs: fetch (budgeted) and load from cache.

Energy flows (one call per month) give half-hourly solar, load, battery and grid flows.
Battery charge comes from cached per-day data-points where present, otherwise it is rebuilt
by integrating the battery flows, re-anchored at every measured reading.
"""
from __future__ import annotations

import calendar
import json
import math
from datetime import date

import numpy as np
import pandas as pd

from .config import Period, Secrets
from .givenergy import (BudgetExhausted, GivEnergy, PagingError, parse_flows, parse_points,
                        to_half_hours)
from .http import AuthError, FetchError, RateLimited


def warn(msg: str) -> None:
    print(f"  ! {msg}")


def chunks_for(periods: list[Period]) -> list[tuple[date, date, str]]:
    """Half-month chunks touching any period: (first, end_exclusive, key), oldest first."""
    months = set()
    for p in periods:
        d = date(p.start.year, p.start.month, 1)
        while d <= p.end:
            months.add(d)
            d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    out = []
    for m in sorted(months):
        nxt = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
        mid = date(m.year, m.month, 16)
        out += [(m, mid, m.strftime("%Y-%m") + "-a"), (mid, nxt, m.strftime("%Y-%m") + "-b")]
    return out


def _client(cfg, secrets: Secrets, allow_fetch: bool) -> GivEnergy | None:
    if not (secrets.get("GIVENERGY_TOKEN") and secrets.serials):
        return None
    return GivEnergy.from_config(secrets["GIVENERGY_TOKEN"], cfg["givenergy"], allow_fetch)


def _serial(cfg, secrets, key="solar_inverter") -> str:
    n = cfg["givenergy"][key]
    if not 1 <= n <= len(secrets.serials):
        raise SystemExit(f"givenergy.{key} = {n} but GIVENERGY_SERIALS lists {len(secrets.serials)}")
    return secrets.serials[n - 1]


def fetch(cfg, secrets: Secrets, periods: list[Period], soc_days: set, allow_fetch: bool) -> dict:
    """Fetch what is missing, energy-flow months first, within the daily call budget."""
    ge = _client(cfg, secrets, allow_fetch)
    if ge is None:
        warn("no GivEnergy credentials")
        return {"todo": 0}
    flow_ser = _serial(cfg, secrets)
    today = pd.Timestamp.now(tz=cfg["site"]["timezone"]).date()
    # a chunk is complete once its (exclusive) end date has started; the chunk in progress is
    # fetched up to yesterday as "<key>-partial" and refreshed once a day (1 call)
    plan = []
    for c in chunks_for(periods):
        if c[1] <= today:
            if not ge.flows_cached(flow_ser, c[2]):
                plan.append(("flows", c))
        elif c[0] < today:
            pk = c[2] + "-partial"
            pp = ge.flows_path(flow_ser, pk)
            fresh = pp.exists() and pd.Timestamp(pp.stat().st_mtime, unit="s", tz="UTC").tz_convert(cfg["site"]["timezone"]).date() >= today
            if not fresh:
                plan.append(("partial", (c[0], today, pk)))
    g = cfg["givenergy"]
    if g.get("fetch_datapoints"):
        soc_ser = _serial(cfg, secrets, "soc_inverter")
        plan += [("day", d) for d in sorted(soc_days) if not ge.is_cached(soc_ser, d)]
    print(f"  GivEnergy: {sum(p[0] in ('flows', 'partial') for p in plan)} half-month(s) of energy flows and "
          f"{sum(p[0] == 'day' for p in plan)} day(s) of readings to fetch; {ge.remaining()} calls available today")
    if allow_fetch and plan:
        fails = 0
        for kind, what in plan:
            try:
                if kind in ("flows", "partial"):
                    first, end_excl, key = what
                    ge.flows_chunk(flow_ser, first, end_excl, key, "inv%d" % g["solar_inverter"],
                                   refresh=(kind == "partial"))
                else:
                    ge.day_raw(_serial(cfg, secrets, "soc_inverter"), what, "inv%d" % g["soc_inverter"])
                fails = 0
            except (BudgetExhausted, RateLimited, AuthError, PagingError) as e:
                warn(str(e))
                break
            except FetchError as e:
                warn(str(e))
                fails += 1
                if fails >= 2:
                    warn("two GivEnergy failures in a row — stopped fetching")
                    break
        print(f"  GivEnergy calls this run: {ge.calls}")
    left = [p for p in plan if (p[0] == "flows" and not ge.flows_cached(flow_ser, p[1][2]))
            or (p[0] == "partial" and not ge.flows_cached(flow_ser, p[1][2]))
            or (p[0] == "day" and not ge.is_cached(_serial(cfg, secrets, "soc_inverter"), p[1]))]
    return {"todo": len(left)}


def flows(cfg, secrets: Secrets, slots: pd.DatetimeIndex) -> pd.DataFrame:
    """Cached energy flows (kWh per half-hour) on the slot grid; NaN where not fetched."""
    ge = _client(cfg, secrets, False)
    cols = ["pv_home", "pv_batt", "pv_grid", "grid_home", "grid_batt", "batt_home", "batt_grid"]
    if ge is None:
        return pd.DataFrame(np.nan, index=slots, columns=cols)
    ser = _serial(cfg, secrets)
    tz = cfg["site"]["timezone"]
    local = slots.tz_convert(tz)
    recs = []
    for m in sorted(set(local.strftime("%Y-%m"))):
        for half in ("a", "b"):
            for key in (f"{m}-{half}", f"{m}-{half}-partial"):  # complete chunk first, else the partial one
                if ge.flows_cached(ser, key):
                    recs += json.loads(ge.flows_path(ser, key).read_text())
                    break
    df = parse_flows(recs, tz).reindex(slots)
    # GivEnergy's records regularly skip one half-hour (mostly 00:30): fill isolated gaps of up
    # to 2 half-hours from their neighbours; longer gaps stay missing.
    df = df.interpolate(method="linear", limit=2, limit_area="inside")
    return df[cols]


def measured(cfg, secrets: Secrets, slots: pd.DatetimeIndex) -> pd.DataFrame:
    """Per-day data-points already in the cache (no fetching): SOC % and solar W."""
    ge = _client(cfg, secrets, False)
    out = pd.DataFrame({"soc_pct": np.nan, "solar_w": np.nan}, index=slots)
    if ge is None:
        return out
    tz = cfg["site"]["timezone"]
    days = sorted(set(slots.tz_convert(tz).date))
    for key, col in (("soc_inverter", "soc_pct"), ("solar_inverter", "solar_w")):
        ser = _serial(cfg, secrets, key)
        pts = []
        for d in days:
            if ge.is_cached(ser, d):
                pts += ge.day_raw(ser, d, "")
        hh = to_half_hours(parse_points(pts)).reindex(slots)
        out[col] = hh[col]
    return out
