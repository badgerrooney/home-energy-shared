"""Self-contained HTML report (output/report.html), regenerated on every run."""
from __future__ import annotations

import base64
import json
import math
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from .config import OUTPUT, Period

SECTORS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def _clean(v, nd=3):
    if v is None:
        return None
    if isinstance(v, (np.floating, float)):
        return None if math.isnan(v) else round(float(v), nd)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    return v


def _arr(s: pd.Series, nd=3) -> list:
    return [_clean(v, nd) for v in s.tolist()]


# header links per provider: (name, url, what, logo file in assets/ or None)
BRANDS = {
    "givenergy": ("GivEnergy", "https://givenergy.cloud/", "batteries &amp; settings", "givenergy.svg"),
    "ecoflow": ("EcoFlow", "https://www.ecoflow.com/", "batteries &amp; settings", None),
    "axle": ("Axle VPP", "https://vpp.axle.energy/", "events &amp; earnings", "axle.png"),
}


def _logo(name) -> str:
    """An official site icon (see assets/SOURCES.md) as a data: URL, or '' if not shipped."""
    f = Path(__file__).resolve().parent / "assets" / (name or "")
    if not name or not f.exists():
        return ""
    mime = "image/svg+xml" if name.endswith(".svg") else "image/png"
    return f"data:{mime};base64," + base64.b64encode(f.read_bytes()).decode()


def _brand_link(b) -> str:
    if not b:
        return ""
    name, url, what, logo = b
    img = f'<img class="logo" src="{_logo(logo)}" alt="" width="20" height="20">' if logo else ""
    return (f'  <a href="{url}" target="_blank" rel="noopener noreferrer">{img}{name} '
            f'<span class="what">{what}</span></a>')


def build(df: pd.DataFrame, m: pd.DataFrame, cfg: dict, period: Period, sens: pd.DataFrame,
          batt: dict | None = None) -> Path:
    full = pd.concat([df, m], axis=1)
    s = full.sum(numeric_only=True)
    t, b = cfg["turbine"], cfg["battery"]
    eff = b["round_trip_eff"]
    k = 365 / period.days
    local = full["local_time"]

    cases = [
        {"key": "base", "name": "Base: spare output exported", "winter": s["value_base_p"] / 100},
        {"key": "real", "name": "Realistic: battery-aware", "winter": s["value_real_p"] / 100},
        {"key": "upper", "name": "Upper bound: all stored at peak", "winter": s["value_upper_p"] / 100},
    ]
    for c in cases:
        c["annual"] = c["winter"] * k

    ub_exp_gbp = float((full["ub_exported_kwh"] * full["export_rate_p"]).sum() / 100)
    parts = [
        ("Replaces peak-rate import", s["displaced_peak_kwh"], s["value_displaced_peak_p"] / 100),
        ("Replaces cheap-rate import", s["displaced_cheap_kwh"], s["value_displaced_cheap_p"] / 100),
        ("Battery, then force-exported 16:30–19:00", s["real_stored_to_export_kwh"], s["real_export_p"] / 100),
        ("Battery, then covers evening peak import", s["real_stored_to_peak_kwh"], s["real_peak_p"] / 100),
        ("Battery, then less overnight charging", s["real_stored_to_cheap_kwh"], s["real_cheap_p"] / 100),
        ("Exported straight away", s["ub_exported_kwh"], ub_exp_gbp),
        ("Curtailed by export limit", s["ub_curtailed_kwh"], 0.0),
        ("Battery losses", s["ub_stored_kwh"] * (1 - eff), 0.0),
    ]

    month = local.dt.strftime("%Y-%m")
    mo = full.groupby(month).agg(kwh=("turbine_net_kwh", "sum"), gbp=("value_real_p", "sum"),
                                 hub=("v_hub", "mean"), sun=("sunshine_h", "sum"),
                                 days=("turbine_net_kwh", "size"))
    monthly = [{"label": pd.Timestamp(i + "-01").strftime("%b %Y"), "kwh": r.kwh, "gbp": r.gbp / 100,
                "hub": r.hub, "sun": r.sun, "days": r.days / 48} for i, r in mo.iterrows()]

    sec = pd.Series(np.array(SECTORS)[((full["dir10"] + 22.5) % 360 // 45).fillna(0).astype(int)],
                    index=full.index).where(full["dir10"].notna())
    total_kwh = full["turbine_net_kwh"].sum()
    sg = full.groupby(sec).agg(hours=("v_hub", "size"), hub=("v_hub", "mean"),
                               kwh=("turbine_net_kwh", "sum")).reindex(SECTORS)
    sectors = [{"dir": d, "hours": (0 if pd.isna(r.hours) else r.hours / 2), "hub": r.hub,
                "kwh": 0 if pd.isna(r.kwh) else r.kwh,
                "share": 0 if pd.isna(r.kwh) or not total_kwh else r.kwh / total_kwh}
               for d, r in sg.iterrows()]

    sens_rows = [{"f": float(f), "kwh": r["turbine_net_kwh"], "base": r["base_gbp"],
                  "real": r["realistic_gbp"], "upper": r["upper_gbp"]} for f, r in sens.iterrows()]

    day = local.dt.date
    peak = ~full["is_offpeak"]
    dly = pd.DataFrame({
        "turbine": full.groupby(day)["turbine_net_kwh"].sum(),
        "solar": full.groupby(day)["solar_kwh"].sum(min_count=1),
        "sun": full.groupby(day)["sunshine_h"].sum(min_count=1),
        "irr": full.groupby(day)["ghi_wm2"].sum(min_count=1) * 0.5 / 1000,
        "hub": full.groupby(day)["v_hub"].mean(),
        "peak_before": full["import_kwh"].where(peak).groupby(day).sum(),
        "gbp": full.groupby(day)["value_real_p"].sum() / 100,
        "soc_known": full.groupby(day)["soc_pct"].count() > 0,
    })
    shaved = (full["displaced_peak_kwh"] + full["real_stored_to_peak_kwh"]).groupby(day).sum()
    dly["peak_after"] = (dly["peak_before"] - shaved).clip(lower=0)
    daily = {"date": [d.isoformat() for d in dly.index]}
    for c in dly.columns:
        daily[c] = _arr(dly[c], 2) if c != "soc_known" else dly[c].tolist()

    slots = {
        "t": local.dt.strftime("%Y-%m-%d %H:%M").tolist(),
        "imp": _arr(full["import_kwh"] * 2, 2), "exp": _arr(full["export_kwh"] * 2, 2),
        "solar": _arr(full["solar_kwh"] * 2, 2), "turb": _arr(full["turbine_w"] / 1000 * t["energy_derate"], 3),
        "soc": _arr(full["soc_pct"], 1), "hub": _arr(full["v_hub"], 2), "ghi": _arr(full["ghi_wm2"], 0),
        "rate": _arr(full["import_rate_p"], 2),
    }

    sur = full["turbine_net_kwh"] > full["import_kwh"].fillna(0)
    soc_days = int(dly.loc[dly.index.isin(local[sur].dt.date.unique()), "soc_known"].sum())
    need_days = int(local[sur].dt.date.nunique())
    coverage = {
        "import": float(full["import_kwh"].notna().mean()), "export": float(full["export_kwh"].notna().mean()),
        "wind": float(full["v10"].notna().mean()), "sun": float(full["ghi_wm2"].notna().mean()),
        "soc_days": soc_days, "soc_need": need_days,
        "solar_days": int(dly["solar"].notna().sum()), "days": period.days,
        "soc_surplus": float(full.loc[sur, "soc_pct"].notna().mean()) if sur.any() else 1.0,
        "tariffs": sorted(set(df.attrs.get("tariff_codes", []))),
    }

    data = {
        "meta": {
            "start": str(period.start), "end": str(period.end), "days": period.days,
            "generated": pd.Timestamp.now(tz=cfg["site"]["timezone"]).strftime("%d %b %Y, %H:%M"),
            "speed_factor": t["speed_factor"], "hub_m": t["hub_height_m"], "rated_w": t["rated_w"],
            "area": t["rotor_area_m2"], "cp": t["cp"], "derate": t["energy_derate"], "standby_w": t["standby_w"],
            "batt_kwh": b["capacity_kwh"], "floor": b.get("forced_export_floor_pct"), "eff": eff,
            "annual_k": k,
        },
        "cases": cases,
        "totals": {"gross": s["turbine_gross_kwh"], "net": s["turbine_net_kwh"],
                   "standby_kwh": s["turbine_gross_kwh"] - s["turbine_net_kwh"],
                   "standby_gbp": s["standby_cost_p"] / 100,
                   "peak_before": float(dly["peak_before"].sum()), "peak_after": float(dly["peak_after"].sum())},
        "parts": [{"name": n, "kwh": kw, "gbp": g} for n, kw, g in parts],
        "monthly": monthly, "sectors": sectors, "sens": sens_rows,
        "daily": daily, "slots": slots, "coverage": coverage,
        "batt": batt,
    }
    payload = json.dumps(data, default=_clean, separators=(",", ":")).replace("</", "<\\/")
    OUTPUT.mkdir(exist_ok=True)
    path = OUTPUT / "report.html"
    html = TEMPLATE.replace("__DATA__", payload)
    html = html.replace("__LINK_INVERTER__", _brand_link(BRANDS.get(cfg.get("inverter", {}).get("provider"))))
    html = html.replace("__LINK_VPP__", _brand_link(BRANDS.get(cfg.get("vpp", {}).get("provider"))))
    html = html.replace("__LOGO_OCTOPUS__", _logo("octopus.png"))
    html = html.replace("__INVERTER_NAME__", (BRANDS.get(cfg.get("inverter", {}).get("provider")) or ("battery/inverter",))[0])
    path.write_text(html, encoding="utf-8")
    return path


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Home energy: battery, tariff and roof turbine</title>
<style>
.viz-root{color-scheme:light;
  --page:#f9f9f9;--surface-1:#ffffff;--text-primary:#191919;--text-secondary:#666666;
  --grid:#e7e7e7;--axis:#c2c2c2;--border:rgba(11,11,11,.10);--ref:#666666;
  --s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600;--s5:#ee7fac;--s6:#008a17;--s7:#9c9c9c;--s8:#ec4647;--s9:#6a4ce2;
  --muted:#b9b9b9;--warning:#fbb315;--good:#0aac23;--wash:rgba(37,125,224,.10)}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{color-scheme:dark;
  --page:#0b0b0b;--surface-1:#191919;--text-primary:#efefef;--text-secondary:#9c9c9c;
  --grid:#303030;--axis:#474747;--border:rgba(255,255,255,.10);--ref:#9c9c9c;
  --s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b;--s6:#0aac23;--s7:#6e6e6e;--s8:#eb6263;--s9:#9887ef;
  --muted:#5a5a5a;--wash:rgba(51,140,237,.14)}}
:root[data-theme="dark"] .viz-root{color-scheme:dark;
  --page:#0b0b0b;--surface-1:#191919;--text-primary:#efefef;--text-secondary:#9c9c9c;
  --grid:#303030;--axis:#474747;--border:rgba(255,255,255,.10);--ref:#9c9c9c;
  --s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b;--s6:#0aac23;--s7:#6e6e6e;--s8:#eb6263;--s9:#9887ef;
  --muted:#5a5a5a;--wash:rgba(51,140,237,.14)}
*{box-sizing:border-box}
html,body{margin:0}
body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif}
.viz-root{background:var(--page);color:var(--text-primary);min-height:100vh;padding:24px 16px 48px}
.wrap{max-width:1120px;margin:0 auto}
header{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;margin-bottom:16px}
.acct{flex:none}
.acct form{margin:0}
h1{font-size:22px;font-weight:600;margin:0 0 4px}
h2{font-size:16px;font-weight:600;margin:0 0 2px}
.sub{color:var(--text-secondary);font-size:13px;line-height:1.45}
.card{background:var(--surface-1);border:1px solid var(--border);border-radius:12px;padding:18px 18px 14px;margin-bottom:16px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}
@media (max-width:820px){.grid2{grid-template-columns:1fr}}
.grid2>.card{margin-bottom:0}
.row{margin-bottom:16px}
.hero{display:flex;flex-wrap:wrap;gap:28px;align-items:flex-end}
.hero .big{font-size:52px;font-weight:600;line-height:1}
.tiles{display:flex;flex-wrap:wrap;gap:12px;flex:1}
.tile{border:1px solid var(--border);border-radius:10px;padding:10px 12px;min-width:150px;flex:1}
.tile .l{font-size:12px;color:var(--text-secondary)}
.tile .v{font-size:22px;font-weight:600;margin-top:2px}
.tile .n{font-size:12px;color:var(--text-secondary);margin-top:2px}
.status{display:flex;gap:10px;align-items:flex-start;font-size:13px;line-height:1.45;border-radius:10px;
  padding:10px 12px;border:1px solid var(--border);margin-bottom:16px;background:var(--surface-1)}
.status .ic{flex:none;width:18px;height:18px;border-radius:50%;display:inline-flex;align-items:center;
  justify-content:center;font-size:12px;font-weight:700;color:#0b0b0b;margin-top:1px}
.legend{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12px;color:var(--text-secondary);margin:8px 0 4px}
.legend span{display:inline-flex;align-items:center;gap:6px}
.sw{width:10px;height:10px;border-radius:3px;display:inline-block}
.ln{width:14px;height:2px;border-radius:1px;display:inline-block}
.chart{position:relative;width:100%}
.chart svg{display:block;overflow:visible}
svg text{font-family:inherit}
.tick{font-size:11px;fill:var(--text-secondary);font-variant-numeric:tabular-nums}
.lab{font-size:12px;fill:var(--text-primary)}
.lab2{font-size:11px;fill:var(--text-secondary)}
details{margin-top:8px;font-size:12px}
summary{cursor:pointer;color:var(--text-secondary);user-select:none}
table{border-collapse:collapse;margin-top:8px;font-size:12px;width:100%}
th,td{text-align:right;padding:5px 8px;border-bottom:1px solid var(--grid);font-variant-numeric:tabular-nums}
th:first-child,td:first-child{text-align:left}
th{color:var(--text-secondary);font-weight:500}
.tblwrap{max-height:320px;overflow:auto}
#tip{position:fixed;pointer-events:none;z-index:10;display:none;background:var(--surface-1);color:var(--text-primary);
  border:1px solid var(--border);border-radius:8px;padding:8px 10px;font-size:12px;line-height:1.5;
  box-shadow:0 4px 16px rgba(0,0,0,.14);min-width:140px}
#tip .t{font-weight:600;margin-bottom:2px}
#tip .r{display:flex;align-items:center;gap:6px;justify-content:space-between}
#tip .r b{font-weight:600;font-variant-numeric:tabular-nums}
.btn,select{font:inherit;font-size:13px;color:var(--text-primary);background:var(--surface-1);border:1px solid var(--border);
  border-radius:8px;padding:5px 10px;cursor:pointer}
.controls{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:6px 0 4px}
.panel-title{font-size:12px;color:var(--text-secondary);margin:10px 0 0}
.links{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 14px}
.links a{display:inline-flex;align-items:center;gap:8px;font-size:13px;font-weight:500;color:var(--text-primary);text-decoration:none;
  border:1px solid var(--border);border-radius:999px;padding:6px 12px;background:var(--surface-1);min-height:36px}
.links a:hover{border-color:var(--text-secondary)}
.links a:focus-visible{outline:2px solid var(--s1);outline-offset:2px}
.links .logo{width:20px;height:20px;border-radius:5px;flex:none;display:block}
.links .what{color:var(--text-secondary);font-weight:400}
.useg{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end;justify-content:space-between;margin:0 0 12px}
.seg{display:inline-flex;border:1px solid var(--border);border-radius:10px;overflow:hidden}
.seg button{font:inherit;font-size:13px;padding:7px 12px;border:0;border-right:1px solid var(--border);background:var(--surface-1);color:var(--text-secondary);cursor:pointer;min-height:36px}
.seg button:last-child{border-right:0}
.seg button[aria-pressed="true"]{background:var(--s1);color:#fff;font-weight:600}
.seg button:focus-visible,.nav button:focus-visible{outline:2px solid var(--s1);outline-offset:-2px}
.nav{display:inline-flex;align-items:center;gap:6px}
.nav .per{font-size:13px;font-weight:600;min-width:150px;text-align:center}
.ugrid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
@media (max-width:980px){.ugrid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:620px){.ugrid{grid-template-columns:minmax(0,1fr)}}
.ucard{border:1px solid var(--border);border-radius:12px;padding:12px 12px 4px;min-width:0}
.ucard .k{font-size:12px;color:var(--text-secondary)}
.ucard .v{font-size:20px;font-weight:600;margin:2px 0 0;font-variant-numeric:tabular-nums}
.ucard .n{font-size:11px;color:var(--text-secondary);min-height:16px}
.ucard .legend{margin:2px 0 0}
.tabs{display:flex;gap:4px;border-bottom:1px solid var(--border);margin:0 0 16px}
.tabs button{font:inherit;font-size:14px;background:none;border:0;border-bottom:2px solid transparent;color:var(--text-secondary);
  padding:10px 14px;cursor:pointer;min-height:44px}
.tabs button[aria-selected="true"]{color:var(--text-primary);border-bottom-color:var(--s1);font-weight:600}
.tabs button:focus-visible{outline:2px solid var(--s1);outline-offset:-2px}
.recs{margin:10px 0 0;padding-left:20px;font-size:14px;line-height:1.55}
.recs li{margin-bottom:8px}.recs b{font-weight:600}
.scale{display:flex;align-items:center;gap:8px;font-size:11px;color:var(--text-secondary);margin-top:6px}
.scale .bar{height:8px;width:160px;border-radius:4px}
.empty{padding:28px;text-align:center;color:var(--text-secondary);font-size:14px}
.notes{font-size:12px;color:var(--text-secondary);line-height:1.55;margin:0;padding-left:18px}
</style>
</head>
<body>
<div class="viz-root">
<div class="wrap">
<header>
  <div>
    <h1>Home energy</h1>
    <div class="sub" id="hdr"></div>
  </div>
  <div class="acct"><!--SIGNOUT--></div>
</header>
<nav class="links" aria-label="Your accounts">
  <a href="https://octopus.energy/dashboard/" target="_blank" rel="noopener noreferrer"><img class="logo" src="__LOGO_OCTOPUS__" alt="" width="20" height="20">Octopus Energy <span class="what">bills &amp; tariff</span></a>
__LINK_INVERTER__
__LINK_VPP__
</nav>
<nav class="tabs" role="tablist" aria-label="Report sections">
  <button role="tab" id="t-battery" aria-controls="tab-battery" aria-selected="true">Battery &amp; tariff</button>
  <button role="tab" id="t-turbine" aria-controls="tab-turbine" aria-selected="false">Roof turbine</button>
</nav>
<div id="tab-turbine" role="tabpanel" aria-labelledby="t-turbine" hidden>
<div id="status"></div>

<section class="card">
  <div class="hero">
    <div>
      <div class="sub" id="winterLbl">Realistic value over the winter</div>
      <div class="big" id="heroVal"></div>
      <div class="sub" id="heroSub"></div>
    </div>
    <div class="tiles" id="tiles"></div>
  </div>
</section>

<section class="card">
  <h2>Where the turbine's output goes (realistic case)</h2>
  <div class="sub">Each kWh is first used in the house in the half-hour it's made; what's left goes to the battery if there's room, or is exported.</div>
  <div class="chart" id="seg" style="margin-top:14px"></div>
  <div class="legend" id="segLegend"></div>
  <details open><summary>Table</summary><div id="segTable"></div></details>
</section>

<div class="grid2 row">
  <section class="card">
    <h2>Value by case</h2>
    <div class="sub">Winter total, 1 Nov – 28 Feb. The battery cases differ only in how stored energy is valued.</div>
    <div class="chart" id="cases" style="margin-top:10px"></div>
    <details><summary>Table</summary><div id="casesTable"></div></details>
  </section>
  <section class="card">
    <h2>Sensitivity to site wind speed</h2>
    <div class="sub">Power rises with the cube of wind speed, so the site correction is the biggest uncertainty.</div>
    <div class="legend" id="sensLegend"></div>
    <div class="chart" id="sens"></div>
    <details><summary>Table</summary><div id="sensTable"></div></details>
  </section>
</div>

<div class="grid2 row">
  <section class="card">
    <h2>Turbine output by month</h2>
    <div class="sub">kWh net of the standby draw.</div>
    <div class="chart" id="monthly" style="margin-top:10px"></div>
    <details><summary>Table</summary><div id="monthlyTable"></div></details>
  </section>
  <section class="card">
    <h2>Output by wind direction</h2>
    <div class="sub">Share of turbine kWh by the direction the wind blew from (10 m).</div>
    <div class="chart" id="rose" style="margin-top:6px"></div>
    <details><summary>Table</summary><div id="roseTable"></div></details>
  </section>
</div>

<section class="card">
  <h2>Day by day</h2>
  <div class="sub">Hover to compare a day across the panels; click any day to open it in the day view below.</div>
  <div class="panel-title">Generation, kWh per day</div>
  <div class="legend" id="dLegend1"></div>
  <div class="chart" id="d1"></div>
  <div class="panel-title">Sunlight, solar radiation kWh/m² per day (flat ground)</div>
  <div class="chart" id="d2"></div>
  <div class="panel-title">Wind at hub height, daily mean m/s</div>
  <div class="chart" id="d3"></div>
  <div class="panel-title">Peak-rate grid import, kWh per day</div>
  <div class="legend" id="dLegend4"></div>
  <div class="chart" id="d4"></div>
  <details><summary>Table</summary><div class="tblwrap" id="dailyTable"></div></details>
</section>

<section class="card" id="dayCard">
  <h2>Day view</h2>
  <div class="controls">
    <button class="btn" id="prev" type="button" aria-label="Previous day">‹</button>
    <select id="daySel" aria-label="Choose a day"></select>
    <button class="btn" id="next" type="button" aria-label="Next day">›</button>
    <span class="sub" id="daySum"></span>
  </div>
  <div class="panel-title">Power, kW (half-hour averages; turbine is modelled)</div>
  <div class="legend" id="pLegend1"></div>
  <div class="chart" id="p1"></div>
  <div class="panel-title">Battery charge, %</div>
  <div class="chart" id="p2"></div>
  <div class="panel-title">Wind at hub height, m/s</div>
  <div class="chart" id="p3"></div>
  <div class="panel-title">Sunlight, W/m² on flat ground</div>
  <div class="chart" id="p4"></div>
  <div class="panel-title">Import rate, p/kWh</div>
  <div class="chart" id="p5"></div>
</section>

<section class="card">
  <h2>Assumptions and data</h2>
  <ul class="notes" id="notes"></ul>
</section>
</div>
<div id="tab-battery" role="tabpanel" aria-labelledby="t-battery">
<div id="bStatus"></div>
<div id="bBody">
<section class="card" id="uCard">
  <div class="useg">
    <div>
      <h2>Usage</h2>
      <div class="sub" id="uSub"></div>
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
      <div class="seg" role="group" aria-label="Timescale" id="uScale">
        <button type="button" data-s="day">Day</button><button type="button" data-s="week">Week</button><button type="button" data-s="month">Month</button><button type="button" data-s="quarter">Quarter</button><button type="button" data-s="year">Year</button>
      </div>
      <div class="nav">
        <button class="btn" type="button" id="uPrev" aria-label="Previous period">‹</button>
        <span class="per" id="uPer" aria-live="polite"></span>
        <button class="btn" type="button" id="uNext" aria-label="Next period">›</button>
      </div>
    </div>
  </div>
  <div class="ugrid" id="uGrid"></div>
</section>
<section class="card">
  <div class="hero">
    <div>
      <div class="sub">Your electricity bill, per year</div>
      <div class="big" id="bHero"></div>
      <div class="sub" id="bHeroSub"></div>
    </div>
    <div class="tiles" id="bTiles"></div>
  </div>
</section>
<section class="card">
  <h2>Your year in money</h2>
  <div class="sub" id="bMoneySub"></div>
  <div id="bMoney"></div>
  <ul class="notes" id="bMoneyNotes" style="margin-top:10px"></ul>
</section>
<section class="card">
  <h2>What to change</h2>
  <div class="sub">Starting from your settings now, each step is measured from the one before, on the last 12 months of your data. <span id="bRateLine"></span></div>
  <ol class="recs" id="bRecs"></ol>
  <details open><summary>Rates, last year's settings and the recommendation, month by month</summary><div id="bSetTable"></div></details>
</section>
<div class="grid2 row">
  <section class="card">
    <h2>Yearly bill by strategy</h2>
    <div class="sub">Energy plus standing charge, scaled to a full year.</div>
    <div class="chart" id="bStrat" style="margin-top:10px"></div>
    <details><summary>Table</summary><div id="bStratTable"></div></details>
  </section>
  <section class="card">
    <h2>Against Predbat's claim</h2>
    <div class="sub" id="bPbSub"></div>
    <div class="chart" id="bPb" style="margin-top:10px"></div>
    <details open><summary>Table</summary><div id="bPbTable"></div></details>
  </section>
</div>
<section class="card">
  <h2>Cost by month</h2>
  <div class="sub">Energy cost only (no standing charge); lower is better.</div>
  <div class="legend" id="bMonLegend"></div>
  <div class="chart" id="bMonthly"></div>
  <details><summary>Table</summary><div id="bMonthlyTable"></div></details>
</section>
<section class="card" id="bAxleCard">
  <h2>Axle VPP events</h2>
  <div class="sub" id="bAxleSub"></div>
  <div class="tiles" id="bAxleTiles" style="margin-top:12px"></div>
  <details open><summary>Every event</summary><div class="tblwrap" id="bAxleTable"></div></details>
</section>
<section class="card">
  <h2>When you pay the peak rate</h2>
  <div class="sub">Average grid import at 29.6p, kWh per day, by month and time of day. Stronger colour means more.</div>
  <div class="chart" id="bHeat" style="margin-top:10px"></div>
  <div class="scale" id="bHeatScale"></div>
</section>
<section class="card">
  <h2>Day by day</h2>
  <div class="sub">Energy cost per day. Click a day to open its plan below.</div>
  <div class="legend" id="bDayLegend"></div>
  <div class="chart" id="bDaily"></div>
</section>
<section class="card" id="bDayCard">
  <h2>Day plan: what happened vs the best plan</h2>
  <div class="controls">
    <button class="btn" id="bPrev" type="button" aria-label="Previous day">‹</button>
    <select id="bDaySel" aria-label="Choose a day"></select>
    <button class="btn" id="bNext" type="button" aria-label="Next day">›</button>
    <span class="sub" id="bDaySum"></span>
  </div>
  <div class="panel-title">Battery charge, %</div>
  <div class="legend" id="bpL1"></div>
  <div class="chart" id="bp1"></div>
  <div class="panel-title">Grid, kW</div>
  <div class="legend" id="bpL2"></div>
  <div class="chart" id="bp2"></div>
  <div class="panel-title">Home use and solar, kW</div>
  <div class="legend" id="bpL3"></div>
  <div class="chart" id="bp3"></div>
  <div class="panel-title">Rates, p/kWh</div>
  <div class="legend" id="bpL4"></div>
  <div class="chart" id="bp4"></div>
</section>
<section class="card">
  <h2>How this is worked out</h2>
  <ul class="notes" id="bNotes"></ul>
</section>
</div>
</div>
</div>
<div id="tip" role="status" aria-live="polite"></div>
</div>

<script>
const D = __DATA__;
const INV = "__INVERTER_NAME__";
const $ = id => document.getElementById(id);
const NS = "http://www.w3.org/2000/svg";
const root = document.querySelector(".viz-root");
const cv = n => getComputedStyle(root).getPropertyValue(n).trim();
const gbp = v => v == null ? "–" : (v < 0 ? "−£" : "£") + Math.abs(v).toFixed(2);
const gbp0 = v => v == null ? "–" : (Math.round(v) < 0 ? "−£" : "£") + Math.abs(Math.round(v)).toLocaleString("en-GB");
const n1 = v => v == null ? "–" : v.toFixed(1);
const n2 = v => v == null ? "–" : v.toFixed(2);
const pct = v => v == null ? "–" : Math.round(v * 100) + "%";
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const MONTHS = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
const fmtDate = d => { const [y,m,dd] = d.split("-"); return `${+dd} ${MONTHS[+m-1]} ${y}`; };
const dow = d => ["Sun","Mon","Tue","Wed","Thu","Fri","Sat"][new Date(d + "T12:00:00").getDay()];

function el(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}
function niceStep(range, n) {
  const raw = range / n, p = Math.pow(10, Math.floor(Math.log10(raw || 1))), f = raw / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
}
function niceMax(v, n = 4) { if (!(v > 0)) return 1; const s = niceStep(v, n); return Math.ceil(v / s) * s; }
function tickFmt(v) { return Math.abs(v) >= 10000 ? (v / 1000) + "K" : (Math.round(v * 100) / 100).toLocaleString("en-GB"); }

// ---------- tooltip ----------
const tip = $("tip");
function showTip(html, ev) {
  tip.innerHTML = html; tip.style.display = "block";
  const w = tip.offsetWidth, h = tip.offsetHeight;
  let x = ev.clientX + 14, y = ev.clientY + 14;
  if (x + w > innerWidth - 8) x = ev.clientX - w - 14;
  if (y + h > innerHeight - 8) y = ev.clientY - h - 14;
  tip.style.left = Math.max(8, x) + "px"; tip.style.top = Math.max(8, y) + "px";
}
function hideTip() { tip.style.display = "none"; }
const tipRow = (color, name, val, line) =>
  `<div class="r"><span style="display:inline-flex;align-items:center;gap:6px">` +
  (color ? `<span class="${line ? "ln" : "sw"}" style="background:${color}"></span>` : "") +
  `${esc(name)}</span><b>${val}</b></div>`;

function legend(id, items) {
  $(id).innerHTML = items.map(i =>
    `<span><span class="${i.line ? "ln" : "sw"}" style="background:${i.color}"></span>${esc(i.name)}</span>`).join("");
}
function table(id, head, rows) {
  $(id).innerHTML = `<table><thead><tr>${head.map(h => `<th>${esc(h)}</th>`).join("")}</tr></thead><tbody>` +
    rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join("")}</tr>`).join("") + `</tbody></table>`;
}
function roundedBar(x, y, w, h, r, dir) {  // dir "up": round top; "right": round right end
  r = Math.min(r, dir === "up" ? h : w, (dir === "up" ? w : h) / 2);
  if (h <= 0 || w <= 0) return "";
  if (dir === "up") return `M${x},${y+h}V${y+r}Q${x},${y} ${x+r},${y}H${x+w-r}Q${x+w},${y} ${x+w},${y+r}V${y+h}Z`;
  if (dir === "down") return `M${x},${y}H${x+w}V${y+h-r}Q${x+w},${y+h} ${x+w-r},${y+h}H${x+r}Q${x},${y+h} ${x},${y+h-r}Z`;
  return `M${x},${y}H${x+w-r}Q${x+w},${y} ${x+w},${y+r}V${y+h-r}Q${x+w},${y+h} ${x+w-r},${y+h}H${x}Z`;
}

// ---------- time/index chart with synced crosshair ----------
// opts: {labels, series:[{name,color,values,kind:'line'|'col'|'step', unit, fmt}], height, yMax, yMin,
//        group, xTicks:(i)=>label|null, tipTitle:(i)=>str, onClick:(i)=>void, ref:{y,label}}
const groups = {};
function indexChart(id, o) {
  const host = $(id); host.innerHTML = "";
  const W = host.clientWidth || 600, H = o.height || 150, m = {l: 40, r: 12, t: 8, b: 22};
  const pw = W - m.l - m.r, ph = H - m.t - m.b, n = o.labels.length;
  const svg = el("svg", {width: W, height: H, role: "img", "aria-label": o.aria || ""}, host);
  const stacks = o.series.filter(s => s.kind === "stack");
  const stackSum = i => stacks.reduce((a, s) => a + Math.max(0, s.values[i] || 0), 0);
  let vmax = o.yMax; if (vmax == null) { let mx = 0; o.series.forEach(s => s.values.forEach(v => { if (v != null && v > mx) mx = v; }));
    if (stacks.length) for (let i = 0; i < n; i++) mx = Math.max(mx, stackSum(i)); vmax = niceMax(mx); }
  let vmin = o.yMin;
  if (vmin == null) { let mn = 0; o.series.forEach(s => s.values.forEach(v => { if (v != null && v < mn) mn = v; })); vmin = mn < 0 ? -niceMax(-mn) : 0; }
  const step = pw / n, X = i => m.l + (i + 0.5) * step, Y = v => m.t + ph - (v - vmin) / (vmax - vmin) * ph;
  const ts = niceStep(vmax - vmin, 3);
  for (let v = vmin; v <= vmax + 1e-9; v += ts) {
    el("line", {x1: m.l, x2: m.l + pw, y1: Y(v), y2: Y(v), stroke: (Math.abs(v) < 1e-9 || v === vmin) ? cv("--axis") : cv("--grid"), "stroke-width": 1}, svg);
    const t = el("text", {x: m.l - 6, y: Y(v) + 4, "text-anchor": "end", class: "tick"}, svg); t.textContent = tickFmt(v);
  }
  for (let i = 0; i < n; i++) { const lab = o.xTicks && o.xTicks(i); if (lab) {
    const t = el("text", {x: X(i), y: H - 6, "text-anchor": "middle", class: "tick"}, svg); t.textContent = lab; } }
  if (o.ref) {
    el("line", {x1: m.l, x2: m.l + pw, y1: Y(o.ref.y), y2: Y(o.ref.y), stroke: cv("--ref"), "stroke-width": 1.5, "stroke-dasharray": "6 4"}, svg);
    const t = el("text", {x: m.l + 4, y: Y(o.ref.y) - 5, "text-anchor": "start", class: "lab2"}, svg); t.textContent = o.ref.label;
  }
  o.series.forEach(s => {
    const col = cv(s.color);
    if (s.kind === "stack") return;   // drawn together below
    if (s.kind === "col") {
      const bw = Math.max(1, Math.min(24, step - 2)), y0 = Y(Math.min(Math.max(0, vmin), vmax)), r = bw >= 8 ? 4 : 1;
      s.values.forEach((v, i) => { if (v == null || v === 0) return;
        el("path", {d: v > 0 ? roundedBar(X(i) - bw / 2, Y(v), bw, y0 - Y(v), r, "up")
                             : roundedBar(X(i) - bw / 2, y0, bw, Y(v) - y0, r, "down"), fill: col}, svg); });
    } else {
      let d = "", pen = false;
      s.values.forEach((v, i) => {
        if (v == null) { pen = false; return; }
        const x = X(i), y = Y(Math.min(Math.max(v, vmin), vmax));
        if (s.kind === "step") { d += pen ? `H${x - step / 2}V${y}H${x + step / 2}` : `M${x - step / 2},${y}H${x + step / 2}`; }
        else d += (pen ? "L" : "M") + x + "," + y;
        pen = true;
      });
      el("path", {d, fill: "none", stroke: col, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round",
        "stroke-dasharray": s.dash ? "5 4" : "none"}, svg);
      if (o.markers) s.values.forEach((v, i) => { if (v == null) return;
        el("circle", {cx: X(i), cy: Y(v), r: 4, fill: col, stroke: cv("--surface-1"), "stroke-width": 2}, svg); });
    }
  });
  if (stacks.length) {   // stacked columns, 2px surface gap between segments, rounded top
    const bw = Math.max(1, Math.min(24, step - 2));
    for (let i = 0; i < n; i++) {
      let base = 0; const segs = stacks.map(s => [s, Math.max(0, s.values[i] || 0)]).filter(x => x[1] > 0);
      segs.forEach(([s, v], k) => {
        const top = base + v, y = Y(top), h = Y(base) - y - (k ? 2 : 0);
        if (h > 0) el("path", {d: k === segs.length - 1 ? roundedBar(X(i) - bw / 2, y, bw, h, bw >= 8 ? 4 : 1, "up")
                                                        : `M${X(i) - bw / 2},${y}h${bw}v${h}h${-bw}Z`, fill: cv(s.color)}, svg);
        base = top;
      });
    }
  }
  const hover = el("g", {}, svg);
  const ov = el("rect", {x: m.l, y: m.t, width: pw, height: ph, fill: "transparent", style: o.onClick ? "cursor:pointer" : ""}, svg);
  const chart = {
    draw(i) {
      hover.innerHTML = ""; if (i == null) return;
      el("line", {x1: X(i), x2: X(i), y1: m.t, y2: m.t + ph, stroke: cv("--axis"), "stroke-width": 1}, hover);
      o.series.forEach(s => { const v = s.values[i]; if (v == null || s.kind === "col" || s.kind === "stack") return;
        el("circle", {cx: X(i), cy: Y(Math.min(Math.max(v, vmin), vmax)), r: 4, fill: cv(s.color), stroke: cv("--surface-1"), "stroke-width": 2}, hover); });
    }
  };
  const g = o.group ? (groups[o.group] = groups[o.group] || []) : [chart];
  if (o.group) g.push(chart);
  const idx = ev => { const r = svg.getBoundingClientRect(); return Math.max(0, Math.min(n - 1, Math.floor((ev.clientX - r.left - m.l) / step))); };
  ov.addEventListener("mousemove", ev => {
    const i = idx(ev); g.forEach(c => c.draw(i));
    showTip(`<div class="t">${esc(o.tipTitle(i))}</div>` + o.series.map(s =>
      tipRow(cv(s.color), s.name, s.values[i] == null ? "no data" : s.fmt(s.values[i]), s.kind !== "col" && s.kind !== "stack")).join("") +
      (o.tipExtra ? o.tipExtra(i) : ""), ev);
  });
  ov.addEventListener("mouseleave", () => { g.forEach(c => c.draw(null)); hideTip(); });
  if (o.onClick) ov.addEventListener("click", ev => o.onClick(idx(ev)));
}

// ---------- header, status, hero ----------
function renderTop() {
  const M = D.meta, C = D.coverage;
  $("hdr").innerHTML = `Modelled from your Octopus, ${INV} and Open-Meteo data · updated ${esc(M.generated)}`;
  const done = C.soc_days >= C.soc_need && C.solar_days >= C.days;
  $("status").innerHTML = done
    ? `<div class="status"><span class="ic" style="background:${cv("--good")}">✓</span><div><b>All data in.</b> Battery charge known for every day that needs it; solar for all ${C.days} days.</div></div>`
    : `<div class="status"><span class="ic" style="background:${cv("--warning")}">!</span><div><b>Battery data still arriving.</b> Battery charge is known for ${C.soc_days} of ${C.soc_need} days that need it, and solar for ${C.solar_days} of ${C.days} days. ${INV} allows 48 calls a day, so the nightly run fills in the rest. Until then, days without battery data are treated as a full battery: the realistic and upper-bound figures will rise; the base case will not change.</div></div>`;
  $("winterLbl").textContent = `Realistic turbine value, winter ${fmtDate(M.start)} – ${fmtDate(M.end)}`;
  const real = D.cases[1];
  $("heroVal").textContent = gbp(real.winter);
  $("heroSub").textContent = `≈ ${gbp0(real.annual)} a year if the whole year were like winter (it isn't: summer is calmer, so this overstates)`;
  const T = D.totals;
  const tiles = [
    ["Turbine output, net", n1(T.net) + " kWh", `after ${n1(T.standby_kwh)} kWh standby draw`],
    ["Base case", gbp(D.cases[0].winter), "spare output exported"],
    ["Upper bound", gbp(D.cases[2].winter), "every stored kWh at peak rate"],
    ["Peak-rate import cut", n1(T.peak_before - T.peak_after) + " kWh", `of ${Math.round(T.peak_before)} kWh over the winter`],
  ];
  $("tiles").innerHTML = tiles.map(t => `<div class="tile"><div class="l">${t[0]}</div><div class="v">${t[1]}</div><div class="n">${t[2]}</div></div>`).join("");
}

// ---------- segmented bar ----------
const SEG_COLORS = ["--s1","--s2","--s3","--s4","--s5","--s6","--s9","--s7"];  // validated adjacent order; losses neutral grey
function renderSeg() {
  const host = $("seg"); host.innerHTML = "";
  const parts = D.parts.map((p, i) => ({...p, color: SEG_COLORS[i]}));
  const tot = parts.reduce((a, p) => a + Math.max(0, p.kwh), 0) || 1;
  const W = host.clientWidth || 600, H = 28;
  const svg = el("svg", {width: W, height: H, role: "img", "aria-label": "Where the turbine output goes: " +
    parts.map(p => `${p.name} ${p.kwh.toFixed(1)} kWh`).join(", ")}, host);
  const shown = parts.filter(p => p.kwh > 0.05);
  const gap = 2, usable = W - gap * (shown.length - 1);
  let x = 0;
  shown.forEach(p => {
    const w = usable * p.kwh / tot;
    const r = el("rect", {x, y: 0, width: Math.max(1, w), height: H, rx: 4, fill: cv(p.color)}, svg);
    const label = Math.round(p.kwh / tot * 100) + "%";
    if (w > label.length * 7 + 14) {
      const dark = p.color === "--s4";
      const t = el("text", {x: x + 7, y: 18, class: "lab", style: `fill:${dark ? "#0b0b0b" : "#ffffff"};font-weight:600`}, svg);
      t.textContent = label;
    }
    r.addEventListener("mousemove", ev => showTip(`<div class="t">${esc(p.name)}</div>` +
      tipRow(null, "Energy", p.kwh.toFixed(1) + " kWh") + tipRow(null, "Share", Math.round(p.kwh / tot * 100) + "%") +
      tipRow(null, "Worth", gbp(p.gbp)), ev));
    r.addEventListener("mouseleave", hideTip);
    x += w + gap;
  });
  legend("segLegend", parts.map(p => ({name: p.name, color: cv(p.color)})));
  const rows = parts.map(p => [esc(p.name), p.kwh.toFixed(1), Math.round(p.kwh / tot * 100) + "%", gbp(p.gbp)]);
  rows.push(["Standby draw of the turbine (10 W, always on)", "−" + D.totals.standby_kwh.toFixed(1), "", gbp(-D.totals.standby_gbp)]);
  rows.push(["<b>Realistic value</b>", "", "", `<b>${gbp(D.cases[1].winter)}</b>`]);
  table("segTable", ["Route", "kWh", "Share", "Worth"], rows);
}

// ---------- horizontal bars: cases ----------
function renderCases() {
  const host = $("cases"); host.innerHTML = "";
  const W = host.clientWidth || 400, rowH = 40, lw = Math.min(210, W * 0.45), H = D.cases.length * rowH;
  const svg = el("svg", {width: W, height: H, role: "img", "aria-label": "Value by case"}, host);
  const max = niceMax(Math.max(...D.cases.map(c => c.winter)) * 1.18);
  const pw = W - lw - 8;
  D.cases.forEach((c, i) => {
    const y = i * rowH + 8, w = Math.max(2, pw * c.winter / max);
    const t = el("text", {x: 0, y: y + 15, class: "lab"}, svg); t.textContent = c.name;
    const bar = el("path", {d: roundedBar(lw, y + 1, w, 22, 4, "right"), fill: cv("--s1")}, svg);
    const v = el("text", {x: lw + w + 6, y: y + 16, class: "lab", style: "font-weight:600"}, svg); v.textContent = gbp(c.winter);
    bar.addEventListener("mousemove", ev => showTip(`<div class="t">${esc(c.name)}</div>` +
      tipRow(null, "Winter", gbp(c.winter)) + tipRow(null, "Annual (winter-only extrapolation)", gbp0(c.annual)), ev));
    bar.addEventListener("mouseleave", hideTip);
  });
  table("casesTable", ["Case", "Winter", "Annual*"], D.cases.map(c => [esc(c.name), gbp(c.winter), gbp0(c.annual)])
    .concat([["<span class='sub'>* winter scaled to a year; overstates, as summer is calmer</span>", "", ""]]));
}

// ---------- sensitivity ----------
function renderSens() {
  const S = D.sens, ser = [
    {name: "Base", color: "--s1", key: "base"}, {name: "Realistic", color: "--s2", key: "real"},
    {name: "Upper bound", color: "--s3", key: "upper"}];
  legend("sensLegend", ser.map(s => ({name: s.name, color: cv(s.color), line: true})));
  const cur = S.findIndex(r => Math.abs(r.f - D.meta.speed_factor) < 1e-9);
  indexChart("sens", {
    labels: S.map(r => r.f), height: 190, markers: true, aria: "Winter value against site wind speed factor",
    series: ser.map(s => ({name: s.name, color: s.color, values: S.map(r => r[s.key]), fmt: gbp})),
    xTicks: i => "×" + S[i].f.toFixed(1), tipTitle: i => `Wind ×${S[i].f.toFixed(1)}: ${S[i].kwh.toFixed(0)} kWh` + (i === cur ? " (current)" : ""),
  });
  table("sensTable", ["Wind speed factor", "Net kWh", "Base", "Realistic", "Upper", "Realistic annual*"],
    S.map(r => ["×" + r.f.toFixed(1) + (Math.abs(r.f - D.meta.speed_factor) < 1e-9 ? " (current)" : ""), r.kwh.toFixed(0),
      gbp(r.base), gbp(r.real), gbp(r.upper), gbp0(r.real * D.meta.annual_k)]));
}

// ---------- monthly columns ----------
function renderMonthly() {
  const Mo = D.monthly;
  indexChart("monthly", {
    labels: Mo.map(r => r.label), height: 180, aria: "Turbine output by month",
    series: [{name: "Turbine output", color: "--s1", kind: "col", values: Mo.map(r => r.kwh), fmt: v => v.toFixed(1) + " kWh"}],
    xTicks: i => Mo[i].label.slice(0, 3), tipTitle: i => `${Mo[i].label}: ${gbp(Mo[i].gbp)} realistic, mean hub wind ${n1(Mo[i].hub)} m/s`,
  });
  const svg = $("monthly").querySelector("svg");
  // value on each cap
  const W = svg.getAttribute("width"), n = Mo.length, pw = W - 52, step = pw / n;
  const vmax = niceMax(Math.max(...Mo.map(r => r.kwh))), ph = 180 - 30;
  Mo.forEach((r, i) => { const t = el("text", {x: 40 + (i + 0.5) * step, y: 8 + ph - r.kwh / vmax * ph - 6, "text-anchor": "middle", class: "lab2"}, svg);
    t.textContent = r.kwh.toFixed(0); });
  table("monthlyTable", ["Month", "Turbine kWh", "Realistic £", "Mean hub wind m/s", "Sunshine hours"],
    Mo.map(r => [r.label, r.kwh.toFixed(1), gbp(r.gbp), n2(r.hub), r.sun == null ? "–" : r.sun.toFixed(0)]));
}

// ---------- wind rose ----------
function renderRose() {
  const host = $("rose"); host.innerHTML = "";
  const W = host.clientWidth || 360, H = Math.min(300, W), cx = W / 2, cy = H / 2, R = H / 2 - 26;
  const svg = el("svg", {width: W, height: H, role: "img", "aria-label": "Share of turbine output by wind direction: " +
    D.sectors.map(s => `${s.dir} ${Math.round(s.share * 100)}%`).join(", ")}, host);
  const maxS = niceMax(Math.max(...D.sectors.map(s => s.share)), 2);
  [0.5, 1].forEach(f => el("circle", {cx, cy, r: R * f, fill: "none", stroke: cv("--grid"), "stroke-width": 1}, svg));
  const rl = el("text", {x: cx + 4, y: cy - R - 4, class: "tick"}, svg); rl.textContent = Math.round(maxS * 100) + "%";
  D.sectors.forEach((s, i) => {
    const a0 = (i * 45 - 19) * Math.PI / 180, a1 = (i * 45 + 19) * Math.PI / 180, r = R * s.share / maxS;
    const p = (a, rr) => [cx + rr * Math.sin(a), cy - rr * Math.cos(a)];
    const [x0, y0] = p(a0, r), [x1, y1] = p(a1, r);
    const w = el("path", {d: r > 0 ? `M${cx},${cy}L${x0},${y0}A${r},${r} 0 0 1 ${x1},${y1}Z` : "", fill: cv("--s1")}, svg);
    const [lx, ly] = p(i * 45 * Math.PI / 180, R + 14);
    const t = el("text", {x: lx, y: ly + 4, "text-anchor": "middle", class: "lab2"}, svg); t.textContent = s.dir;
    const hit = el("path", {d: (() => { const [a, b] = p(a0, R), [c, d] = p(a1, R); return `M${cx},${cy}L${a},${b}A${R},${R} 0 0 1 ${c},${d}Z`; })(), fill: "transparent"}, svg);
    hit.addEventListener("mousemove", ev => showTip(`<div class="t">Wind from ${s.dir}</div>` +
      tipRow(null, "Share of output", Math.round(s.share * 100) + "%") + tipRow(null, "Output", s.kwh.toFixed(1) + " kWh") +
      tipRow(null, "Hours", s.hours.toFixed(0)) + tipRow(null, "Mean hub wind", s.hub == null ? "–" : n2(s.hub) + " m/s"), ev));
    hit.addEventListener("mouseleave", hideTip);
  });
  table("roseTable", ["From", "Share", "kWh", "Hours", "Mean hub wind m/s"],
    D.sectors.map(s => [s.dir, Math.round(s.share * 100) + "%", s.kwh.toFixed(1), s.hours.toFixed(0), s.hub == null ? "–" : n2(s.hub)]));
}

// ---------- daily panels ----------
let dayIndex = 0;
function renderDaily() {
  groups.daily = [];
  const Dd = D.daily, n = Dd.date.length;
  const xt = i => { const [y, m, d] = Dd.date[i].split("-"); return d === "01" ? MONTHS[+m - 1] : null; };
  const tt = i => `${dow(Dd.date[i])} ${fmtDate(Dd.date[i])}`;
  const click = i => { dayIndex = i; renderDay(); $("dayCard").scrollIntoView({behavior: "smooth", block: "start"}); };
  const k = v => v.toFixed(1) + " kWh";
  legend("dLegend1", [{name: "Turbine (modelled)", color: cv("--s1"), line: true}, {name: "Solar (measured)", color: cv("--s2"), line: true}]);
  indexChart("d1", {labels: Dd.date, height: 140, group: "daily", xTicks: xt, tipTitle: tt, onClick: click, aria: "Daily turbine and solar generation",
    series: [{name: "Turbine", color: "--s1", values: Dd.turbine, fmt: k}, {name: "Solar", color: "--s2", values: Dd.solar, fmt: k}]});
  indexChart("d2", {labels: Dd.date, height: 110, group: "daily", xTicks: xt, tipTitle: tt, onClick: click, aria: "Daily sunshine hours",
    series: [{name: "Solar radiation", color: "--s4", kind: "col", values: Dd.irr, fmt: v => v.toFixed(2) + " kWh/m²"}],
    tipExtra: i => tipRow(null, "Sunshine (Open-Meteo)", n1(Dd.sun[i]) + " h")});
  indexChart("d3", {labels: Dd.date, height: 110, group: "daily", xTicks: xt, tipTitle: tt, onClick: click, aria: "Daily mean wind at hub height",
    series: [{name: "Hub wind", color: "--s3", values: Dd.hub, fmt: v => v.toFixed(1) + " m/s"}],
    ref: {y: 3, label: "cut-in 3 m/s"}});
  legend("dLegend4", [{name: "Actual", color: cv("--s7"), line: true}, {name: "With turbine (realistic)", color: cv("--s1"), line: true}]);
  indexChart("d4", {labels: Dd.date, height: 140, group: "daily", xTicks: xt, tipTitle: tt, onClick: click, aria: "Daily peak-rate import before and after the turbine",
    series: [{name: "Actual", color: "--s7", values: Dd.peak_before, fmt: k}, {name: "With turbine", color: "--s1", values: Dd.peak_after, fmt: k}]});
  table("dailyTable", ["Day", "Turbine kWh", "Solar kWh", "Sunshine h", "Radiation kWh/m²", "Hub wind m/s", "Peak import kWh", "With turbine", "Realistic £"],
    Dd.date.map((d, i) => [`${dow(d)} ${fmtDate(d)}`, n2(Dd.turbine[i]), n2(Dd.solar[i]), n1(Dd.sun[i]), n2(Dd.irr[i]),
      n1(Dd.hub[i]), n2(Dd.peak_before[i]), n2(Dd.peak_after[i]), gbp(Dd.gbp[i])]));
}

// ---------- day view ----------
function renderDay() {
  groups.day = [];
  const Dd = D.daily, S = D.slots, day = Dd.date[dayIndex];
  $("daySel").value = String(dayIndex);
  const idx = []; S.t.forEach((t, i) => { if (t.startsWith(day)) idx.push(i); });
  const pick = a => idx.map(i => a[i]);
  const labels = pick(S.t).map(t => t.slice(11));
  const xt = i => labels[i].endsWith(":00") && +labels[i].slice(0, 2) % 3 === 0 ? labels[i] : null;
  const tt = i => `${fmtDate(day)} ${labels[i]}`;
  const kw = v => v.toFixed(2) + " kW";
  $("daySum").textContent = `Turbine ${n2(Dd.turbine[dayIndex])} kWh · solar ${Dd.solar[dayIndex] == null ? "not fetched yet" : n2(Dd.solar[dayIndex]) + " kWh"} · sunshine ${n1(Dd.sun[dayIndex])} h · worth ${gbp(Dd.gbp[dayIndex])}`;
  legend("pLegend1", [{name: "Grid import", color: cv("--s7"), line: true}, {name: "Export", color: cv("--s5"), line: true},
    {name: "Solar", color: cv("--s2"), line: true}, {name: "Turbine (modelled)", color: cv("--s1"), line: true}]);
  indexChart("p1", {labels, height: 170, group: "day", xTicks: xt, tipTitle: tt, aria: "Half-hourly power",
    series: [{name: "Grid import", color: "--s7", values: pick(S.imp), fmt: kw}, {name: "Export", color: "--s5", values: pick(S.exp), fmt: kw},
             {name: "Solar", color: "--s2", values: pick(S.solar), fmt: kw}, {name: "Turbine", color: "--s1", values: pick(S.turb), fmt: kw}]});
  indexChart("p2", {labels, height: 110, group: "day", xTicks: xt, tipTitle: tt, yMax: 100, aria: "Battery charge",
    series: [{name: "Battery", color: "--s3", values: pick(S.soc), fmt: v => v.toFixed(0) + "%"}],
    ref: D.meta.floor != null ? {y: D.meta.floor, label: `forced-export floor ${D.meta.floor}%`} : null});
  indexChart("p3", {labels, height: 100, group: "day", xTicks: xt, tipTitle: tt, aria: "Wind at hub height",
    series: [{name: "Hub wind", color: "--s3", values: pick(S.hub), fmt: v => v.toFixed(1) + " m/s"}], ref: {y: 3, label: "cut-in 3 m/s"}});
  indexChart("p4", {labels, height: 100, group: "day", xTicks: xt, tipTitle: tt, aria: "Solar radiation",
    series: [{name: "Sunlight", color: "--s4", kind: "col", values: pick(S.ghi), fmt: v => v.toFixed(0) + " W/m²"}]});
  indexChart("p5", {labels, height: 90, group: "day", xTicks: xt, tipTitle: tt, aria: "Import rate",
    series: [{name: "Import rate", color: "--s7", kind: "step", values: pick(S.rate), fmt: v => v.toFixed(2) + "p"}]});
}
function setupDay() {
  const Dd = D.daily;
  $("daySel").innerHTML = Dd.date.map((d, i) => `<option value="${i}">${dow(d)} ${fmtDate(d)}${Dd.soc_known[i] ? "" : " (no battery data yet)"}</option>`).join("");
  let best = 0; Dd.turbine.forEach((v, i) => { if (v > Dd.turbine[best]) best = i; });
  dayIndex = best;
  $("daySel").addEventListener("change", e => { dayIndex = +e.target.value; renderDay(); });
  $("prev").addEventListener("click", () => { dayIndex = Math.max(0, dayIndex - 1); renderDay(); });
  $("next").addEventListener("click", () => { dayIndex = Math.min(Dd.date.length - 1, dayIndex + 1); renderDay(); });
}

function renderNotes() {
  const M = D.meta, C = D.coverage;
  const items = [
    `Turbine: ${M.area} m² rotor, Cp ${M.cp}, ${M.rated_w} W rated, ${M.hub_m} m hub, cut-in 3 m/s, cut-out 25 m/s; output × ${M.derate} for roof turbulence and inverter losses; ${M.standby_w} W standby draw at all times.`,
    `Wind: Open-Meteo historical reanalysis for your location, scaled to hub height using the hour's own 10 m/100 m wind profile, × ${M.speed_factor} site factor. Hourly averages miss gusts, so short bursts of output are understated.`,
    `Valuation: each half-hour, turbine output first replaces that half-hour's grid import at its actual rate. Spare output goes into the battery if it has room (${M.batt_kwh} kWh, up to 95%, ${Math.round(M.eff * 100)}% round trip), otherwise it is exported.`,
    `Realistic case: stored energy is force-exported if it would lift the battery above the ${M.floor}% floor between 16:30 and 19:00, otherwise used for evening peak-rate import; anything left by 05:30 only reduces cheap overnight charging.`,
    `Rates: from the Octopus API (${C.tariffs.map(esc).join(", ") || "fallback rates"}). Cheap import 23:30–05:30. The EV charges only in that window.`,
    `Data coverage: import ${pct(C.import)}, export ${pct(C.export)}, wind ${pct(C.wind)}, sunlight ${pct(C.sun)}; battery charge for ${C.soc_days}/${C.soc_need} days that need it; solar for ${C.solar_days}/${C.days} days.`,
    `Sunlight: Open-Meteo hourly sunshine duration and solar radiation on flat ground (not on your panels' tilt), shown for context; it does not enter the turbine figures.`,
    `Not modelled: the turbine's extra charge changing how the battery or Axle VPP would have behaved; summer.`,
  ];
  $("notes").innerHTML = items.map(t => `<li>${t}</li>`).join("");
}


// ================= Battery & tariff tab =================
const B = D.batt;
const SNAME = {actual: "Last year, actual (meters)", replay: "Last year's behaviour (model)", current: "Your settings now",
  charge0530: "…charging to 05:30", start16: "…and export from 16:00", seasonal: "…and seasonal floors",
  seasonal_axle: "Recommended (with Axle reserve)", target_only: "Charge to 100% only",
  fixed: "Best fixed settings by month", dynamic: "Automatic, Predbat-style", optimum: "Best possible (hindsight)"};
const SCOL = {actual: "--s7", replay: "--s4", current: "--s5", seasonal_axle: "--s2", fixed: "--s2", dynamic: "--s3", optimum: "--s1"};
const monthName = m => { const [y, mm] = m.split("-"); return `${MONTHS[+mm - 1]} ${y}`; };
let bDay = 0;

function barList(id, rows, fmt) {  // rows: [{label, value, color, note}], supports negatives
  const host = $(id); host.innerHTML = "";
  const W = host.clientWidth || 420, rowH = 38, lw = Math.min(230, W * 0.46), H = rows.length * rowH;
  const svg = el("svg", {width: W, height: H, role: "img", "aria-label": rows.map(r => `${r.label} ${fmt(r.value)}`).join(", ")}, host);
  const lo = Math.min(0, ...rows.map(r => r.value)), hi = Math.max(0, ...rows.map(r => r.value));
  const span = (hi - lo) * 1.25 || 1, pw = W - lw - 8;
  const X = v => lw + (v - lo * 1.25) / span * pw, x0 = X(0);
  el("line", {x1: x0, x2: x0, y1: 0, y2: H, stroke: cv("--axis"), "stroke-width": 1}, svg);
  rows.forEach((r, i) => {
    const y = i * rowH + 8;
    const t = el("text", {x: 0, y: y + 15, class: "lab"}, svg); t.textContent = r.label;
    const x1 = X(r.value), w = Math.abs(x1 - x0);
    const bar = r.value >= 0
      ? el("path", {d: roundedBar(x0, y + 1, Math.max(2, w), 22, 4, "right"), fill: cv(r.color || "--s1")}, svg)
      : el("path", {d: roundedBar(x1, y + 1, Math.max(2, w), 22, 4, "right"), fill: cv(r.color || "--s1"), transform: `rotate(180 ${x1 + w / 2} ${y + 12})`}, svg);
    const v = el("text", {x: r.value >= 0 ? x1 + 6 : x1 - 6, y: y + 16, "text-anchor": r.value >= 0 ? "start" : "end", class: "lab", style: "font-weight:600"}, svg);
    v.textContent = fmt(r.value);
    bar.addEventListener("mousemove", ev => showTip(`<div class="t">${esc(r.label)}</div>` + tipRow(null, "Value", fmt(r.value)) + (r.note ? `<div class="sub">${esc(r.note)}</div>` : ""), ev));
    bar.addEventListener("mouseleave", hideTip);
  });
}

function renderBattery() {
  const rbKeys = Object.keys(B.rates_by_month || {}).sort(), RB = B.rates_by_month || {}, RL = RB[rbKeys[rbKeys.length - 1]] || {};
  const WIN = (B.seasonal && B.seasonal.window) || ["16:00", "19:00"];
  const rng = k => { const v = rbKeys.map(m => RB[m][k]).filter(x => x != null && !isNaN(x)); if (!v.length) return "?";
    const lo = Math.min(...v), hi = Math.max(...v); return Math.abs(hi - lo) < 0.5 ? `${n1(lo)}p` : `${n1(lo)}–${n1(hi)}p`; };
  if (!B || !B.known_days) {
    $("bStatus").innerHTML = `<div class="status"><span class="ic" style="background:${cv("--warning")}">!</span><div><b>Waiting for data.</b> This tab needs ${INV}'s half-hourly energy flows (one call per month). The nightly run fetches them; the tab fills in automatically after that.</div></div>`;
    $("bBody").hidden = true; return;
  }
  $("bBody").hidden = false;
  const R = B.results, k = B.annual_k, full = B.known_days >= B.days;
  $("bStatus").innerHTML = full ? "" : `<div class="status"><span class="ic" style="background:${cv("--warning")}">!</span><div><b>Based on ${B.known_days} of ${B.days} days so far.</b> Yearly figures are scaled up from those days, so they lean towards the season covered. They update on every run as more months arrive.</div></div>`;
  $("bHero").textContent = gbp0(R.actual.annual_bill_gbp);
  $("bHeroSub").textContent = (R.actual.annual_bill_gbp < 0 ? "A net credit: export earnings exceed what you pay. " : "") +
    `${fmtDate(B.period[0])} – ${fmtDate(B.period[1])}, including ${gbp0(B.standing_gbp * k)} standing charge` + (full ? "" : " (scaled to a year)");
  const save = (a, b) => (R[a].energy_gbp - R[b].energy_gbp) * k;
  const NOW = B.now || {}, SEA = B.seasonal || {}, AX = B.axle || {};
  const REC = "seasonal_axle";
  const tiles = [
    ["Saving vs your settings now", gbp0(save("current", REC)) + "/yr", `now: ${NOW.target}% overnight (to ${NOW.charge_end}), export from ${NOW.start} to ${NOW.floor}%`],
    ["Saving vs last year", gbp0(save("actual", REC)) + "/yr", "recommended settings vs your actual bill"],
    ["Best possible on top", gbp0(save(REC, "optimum")) + "/yr", "perfect hindsight: a ceiling"],
    ["Model check", (B.calibration >= 0 ? "+" : "") + (B.calibration * 100).toFixed(1) + "%", "replay of last year's behaviour vs your real bill"],
  ];
  $("bTiles").innerHTML = tiles.map(t => `<div class="tile"><div class="l">${t[0]}</div><div class="v">${t[1]}</div><div class="n">${t[2]}</div></div>`).join("");

  // recommendations, each measured from the step before, starting from your settings now
  const months = Object.keys(B.fixed_by_month), inf = B.inferred || {};
  const sm = (SEA.summer_months || []).map(m => MONTHS[m - 1]);
  const smTxt = sm.length ? `${sm[0]}–${sm[sm.length - 1]}` : "summer";
  const recs = [];
  const sNow = save("actual", "current");
  recs.push(`<b>Keep charging to 100% overnight.</b> Your change from last year's behaviour is worth about <b>${gbp0(sNow)} a year</b> on its own: cheap-rate energy (${rng('cheap')}, about ${n1(RL.cheap / 0.9)}p after battery losses) replaces peak import at ${rng('peak')} or earns ${rng('export_peak')} at the export peak.`);
  const s05 = save("current", "charge0530");
  if (NOW.charge_end && NOW.charge_end !== "05:30") recs.push(`<b>Let the battery charge until 05:30, not ${NOW.charge_end}.</b> The cheap rate runs to 05:30; stopping earlier means the battery covers the house on cheap-rate time, using energy worth 30p+ later. About <b>${gbp0(s05)} a year</b>.`);
  const s16 = save("charge0530", "start16");
  const winTxt = `${NOW.start}–${NOW.end}`;
  if (s16 >= 5) recs.push(`<b>Force-export ${WIN[0]}–${WIN[1]} (now ${winTxt}).</b> That is your tariff's export peak (set in config). About <b>${gbp0(s16)} a year</b>.`);
  else if (NOW.end && NOW.end > "19:00") recs.push(`<b>Your export window (${winTxt}) is fine; end it at ${WIN[1]}.</b> The start time makes almost no difference (${gbp0(Math.abs(s16))} a year either way), because the battery reaches its floor quickly. But the export peak ends at ${WIN[1]}: anything still exported after that earns only the day rate (about ${n1(RL.export_day)}p) and is bought back at ${n1(RL.peak)}p later.`);
  else recs.push(`<b>Your export window (${winTxt}) is fine.</b> Starting at 16:00 instead would change the bill by about ${gbp0(Math.abs(s16))} a year.`);
  const sS = save("start16", "seasonal");
  const winterWhy = RL.peak > RL.export_peak + 1
    ? `In winter, peak import (${n1(RL.peak)}p) costs more than export pays (${n1(RL.export_peak)}p), so keeping charge for your evening use beats exporting it and buying it back.`
    : `In winter, export (${n1(RL.export_peak)}p) pays about as much as peak import (${n1(RL.peak)}p), so the winter floor mainly decides when the battery's energy is used.`;
  if (rbKeys.length) $("bRateLine").textContent = ` Latest rates (${monthName(rbKeys[rbKeys.length - 1])}): ${n2(RL.cheap)}p cheap and ${n2(RL.peak)}p peak import, ${n2(RL.export_peak)}p export at the peak.`;
  recs.push(`<b>Seasonal export floor: ${SEA.winter_floor}% October–March, ${SEA.summer_floor}% ${smTxt}.</b> ${winterWhy} In summer the battery is still well charged at ${WIN[1]} and often has charge left when the cheap rate starts, worth only the overnight rate; exporting down to ${SEA.summer_floor}% earns about <b>${gbp0(sS)} a year</b>.`);
  if (AX.events && AX.events.length) recs.push(`<b>On Axle event days, keep a reserve.</b> With these settings ${AX.at_risk_events} of ${AX.events.length} events (${gbp(AX.at_risk_gbp)} of payments) would have found the battery low. Events are announced the day before or at least 2 hours ahead; raising that day's export floor to cover the event costs about ${gbp(Math.max(0, AX.reserve_cost_gbp))} a year in Flux export, to protect ${gbp(AX.at_risk_gbp)}.`);
  recs.push(`<b>Beyond that, little is left for fixed settings.</b> A Predbat-style daily rule comes to ${gbp0(Math.abs(save(REC, "dynamic")))} a year ${save(REC, "dynamic") > 0 ? "better" : "worse"} than these settings; the best possible schedule, with perfect foresight, is ${gbp0(save(REC, "optimum"))} a year better.`);
  $("bRecs").innerHTML = recs.map(r => `<li>${r}</li>`).join("");

  const mrow = Object.fromEntries(B.monthly.map(r => [r.month, r]));
  const RS = B.rate_sources || {};
  table("bSetTable", ["Month", "Rates: cheap / peak import, peak export", "Last year (approx.)", "Recommended", "Actual cost", "Recommended cost"],
    months.map(m => { const i = inf[m] || {}, r = RB[m] || {}, summer = (SEA.summer_months || []).includes(+m.slice(5));
      return [monthName(m),
        `${n2(r.cheap)}p / ${n2(r.peak)}p, ${n2(r.export_peak)}p` + (RS[m] && RS[m] !== "api" ? ` <span class="sub">(${RS[m]})</span>` : ""),
        `${i.target != null ? "~" + i.target + "%" : "–"}; ${i.floor < 100 ? `export from ${i.start} to ~${i.floor}%` : "no forced export"}`,
        `100% (23:30–05:30); export to ${summer ? SEA.summer_floor : SEA.winter_floor}%`,
        mrow[m] ? gbp(mrow[m].actual) : "–", mrow[m] ? gbp(mrow[m][REC]) : "–"]; }));

  // strategies
  const order = ["actual", "current", "seasonal_axle", "dynamic", "optimum"];
  barList("bStrat", order.map(n => ({label: SNAME[n], value: R[n].annual_bill_gbp, color: "--s1"})), gbp0);
  table("bStratTable", ["Strategy", "Bill £/yr", "Import kWh", "Export kWh", "Peak-rate import kWh", "Saving vs no system £/yr"],
    order.map(n => [SNAME[n], gbp0(R[n].annual_bill_gbp), (R[n].import_kwh * k).toFixed(0), (R[n].export_kwh * k).toFixed(0),
      (R[n].peak_import_kwh * k).toFixed(0), gbp0(R[n].saving_vs_none_annual)]));

  // Predbat
  $("bPbSub").textContent = `Predbat quotes a median saving of ${gbp0(B.predbat.saving)} a year and a ${Math.round(B.predbat.reduction * 100)}% bill reduction (against the UK average bill of ${gbp0(B.predbat.uk_bill)}) for homes with 6+ kW solar and 12–20+ kWh batteries. Savings below are against the bill this household would pay with no solar or battery (${gbp0(B.no_system_annual_gbp)} a year).`;
  barList("bPb", [
    {label: "Predbat median", value: B.predbat.saving, color: "--s7"},
    {label: "You now", value: R.actual.saving_vs_none_annual, color: "--s1"},
    {label: "You, recommended settings", value: R.actual.saving_vs_none_annual + save("actual", "seasonal_axle"), color: "--s1"},
    {label: "You, best possible", value: R.actual.saving_vs_none_annual + save("actual", "optimum"), color: "--s1"},
  ], gbp0);
  const red = n => Math.round((B.predbat.uk_bill - (R.actual.annual_bill_gbp - (n ? save("actual", n) : 0))) / B.predbat.uk_bill * 100) + "%";
  table("bPbTable", ["Measure", "Predbat median", "Last year", "Recommended", "Best possible"], [
    ["Saving vs no solar/battery, £/yr", gbp0(B.predbat.saving), gbp0(R.actual.saving_vs_none_annual), gbp0(R.actual.saving_vs_none_annual + save("actual", "seasonal_axle")), gbp0(R.actual.saving_vs_none_annual + save("actual", "optimum"))],
    [`Bill reduction vs UK average ${gbp0(B.predbat.uk_bill)}`, Math.round(B.predbat.reduction * 100) + "%", red(null), red("seasonal_axle"), red("optimum")],
    ["<span class='sub'>Homes that use a lot of electricity (an EV, home working, a large household) find the bill-reduction measure harsher than the saving measure.</span>", "", "", "", ""]]);

  // monthly
  const Mo = B.monthly, ms = ["actual", "seasonal_axle", "optimum"];
  legend("bMonLegend", ms.map(n => ({name: SNAME[n], color: cv(SCOL[n]), line: true})));
  indexChart("bMonthly", {labels: Mo.map(r => r.month), height: 190, markers: true, aria: "Monthly energy cost by strategy",
    series: ms.map(n => ({name: SNAME[n], color: SCOL[n], values: Mo.map(r => r[n]), fmt: gbp})),
    yMin: Math.min(0, ...Mo.flatMap(r => ms.map(n => r[n]))) < 0 ? -niceMax(-Math.min(...Mo.flatMap(r => ms.map(n => r[n])))) : 0,
    xTicks: i => MONTHS[+Mo[i].month.slice(5) - 1], tipTitle: i => `${monthName(Mo[i].month)} (${Mo[i].days} days)`});
  table("bMonthlyTable", ["Month", "Days", "Actual", "Settings now (model)", "Recommended", "Automatic", "Best possible", "Home use kWh", "Solar kWh"],
    Mo.map(r => [monthName(r.month), r.days, gbp(r.actual), gbp(r.current), gbp(r.seasonal_axle), gbp(r.dynamic), gbp(r.optimum), r.load.toFixed(0), r.solar.toFixed(0)]));

  renderUsage();
  renderMoney();
  renderAxle();
  renderHeat();
  // daily
  const Dy = B.daily;
  legend("bDayLegend", [{name: SNAME.actual, color: cv(SCOL.actual), line: true}, {name: SNAME.optimum, color: cv(SCOL.optimum), line: true}]);
  const lo = Math.min(0, ...Dy.optimum, ...Dy.actual);
  indexChart("bDaily", {labels: Dy.date, height: 160, aria: "Daily energy cost", yMin: lo < 0 ? -niceMax(-lo) : 0,
    series: [{name: "Actual", color: SCOL.actual, values: Dy.actual, fmt: gbp}, {name: "Best possible", color: SCOL.optimum, values: Dy.optimum, fmt: gbp}],
    xTicks: i => Dy.date[i].endsWith("-01") ? MONTHS[+Dy.date[i].slice(5, 7) - 1] : null,
    tipTitle: i => `${dow(Dy.date[i])} ${fmtDate(Dy.date[i])}`,
    onClick: i => { bDay = i; renderBDay(); $("bDayCard").scrollIntoView({behavior: "smooth", block: "start"}); }});
  renderBDay();
  renderBNotes();
}




// ---------- usage grid: six charts, one timescale ----------
let U = null, uScale = "month", uAnchor = null;
const UCARDS = [
  {key: "load", title: "Home use", sub: "including the EV", unit: "kWh", series: [{name: "Home use", color: "--s1", kind: "col"}]},
  {key: "solar", title: "Solar", sub: "generated", unit: "kWh", series: [{name: "Solar", color: "--s4", kind: "col"}]},
  {key: "imp", title: "Bought from the grid", sub: "", unit: "kWh",
   series: [{name: "Cheap rate", color: "--s3", kind: "stack", key: "impCheap"}, {name: "Peak rate", color: "--s2", kind: "stack", key: "impPeak"}]},
  {key: "exp", title: "Sold to the grid", sub: "export", unit: "kWh", series: [{name: "Export", color: "--s6", kind: "col"}]},
  {key: "cost", title: "Net cost", sub: "energy only; below zero = credit", unit: "£", series: [{name: "Net cost", color: "--s5", kind: "col"}]},
  {key: "soc", title: "Battery level", sub: "average, approximate", unit: "%", series: [{name: "Battery", color: "--s3", kind: "line"}]},
];
const isoDay = d => d.toISOString().slice(0, 10);
const addDays = (s, n) => { const d = new Date(s + "T12:00:00Z"); d.setUTCDate(d.getUTCDate() + n); return isoDay(d); };
const monday = s => { const d = new Date(s + "T12:00:00Z"); return addDays(s, -((d.getUTCDay() + 6) % 7)); };
const MON = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
const dshort = s => `${+s.slice(8)} ${MON[+s.slice(5, 7) - 1]}`;

function usageData() {
  const S = B.slots, n = S.t.length;
  const u = {d: [], hm: [], load: [], solar: [], impCheap: [], impPeak: [], exp: [], cost: [], soc: [], known: S.known};
  for (let i = 0; i < n; i++) {
    const imp = (S.imp[i] || 0) / 2, exp = (S.exp[i] || 0) / 2, cheap = (S.ir[i] || 0) < 15;
    u.d.push(S.t[i].slice(0, 10)); u.hm.push(S.t[i].slice(11));
    u.load.push((S.load[i] || 0) / 2); u.solar.push((S.solar[i] || 0) / 2);
    u.impCheap.push(cheap ? imp : 0); u.impPeak.push(cheap ? 0 : imp); u.exp.push(exp);
    u.cost.push((imp * (S.ir[i] || 0) - exp * (S.er[i] || 0)) / 100); u.soc.push(S.soc[i]);
  }
  u.first = u.d[0]; u.last = u.d[n - 1];
  u.lastKnown = u.last;                      // the latest day with complete data (meter readings lag a day or so)
  for (let i = n - 1; i >= 0; i--) if (S.known[i]) { u.lastKnown = u.d[i]; break; }
  return u;
}

// buckets for the current scale and anchor: [{key, label, tick, test(i)}]
function usageBuckets() {
  const a = uAnchor;
  if (uScale === "day") {
    const idx = []; U.d.forEach((d, i) => { if (d === a) idx.push(i); });
    return {title: `${dow(a)} ${fmtDate(a)}`, per: "half-hour",
            buckets: idx.map(i => ({label: `${dshort(a)} ${U.hm[i]}`, tick: U.hm[i].endsWith(":00") && +U.hm[i].slice(0, 2) % 6 === 0 ? U.hm[i] : null, idx: [i]}))};
  }
  const byDay = {}; U.d.forEach((d, i) => (byDay[d] = byDay[d] || []).push(i));
  const days = (from, to) => { const out = []; for (let d = from; d <= to; d = addDays(d, 1)) out.push(d); return out; };
  if (uScale === "week" || uScale === "month") {
    const from = uScale === "week" ? monday(a) : a.slice(0, 8) + "01";
    const to = uScale === "week" ? addDays(from, 6) : addDays(isoDay(new Date(Date.UTC(+a.slice(0, 4), +a.slice(5, 7), 1))), -1);
    const list = days(from, to);
    return {title: uScale === "week" ? `Week of ${dshort(from)} ${from.slice(0, 4)}` : `${MON[+a.slice(5, 7) - 1]} ${a.slice(0, 4)}`, per: "day",
            buckets: list.map((d, k) => ({label: `${dow(d)} ${fmtDate(d)}`,
              tick: uScale === "week" ? dow(d) : (k === 0 || +d.slice(8) % 5 === 0 ? String(+d.slice(8)) : null), idx: byDay[d] || []}))};
  }
  if (uScale === "quarter") {
    const q = Math.floor((+a.slice(5, 7) - 1) / 3), y = +a.slice(0, 4);
    const from = isoDay(new Date(Date.UTC(y, q * 3, 1))), to = addDays(isoDay(new Date(Date.UTC(y, q * 3 + 3, 1))), -1);
    const weeks = {}; days(from, to).forEach(d => { const w = monday(d); (weeks[w] = weeks[w] || []).push(...(byDay[d] || [])); });
    return {title: `Q${q + 1} ${y} (${MON[q * 3]}–${MON[q * 3 + 2]})`, per: "week",
            buckets: Object.keys(weeks).sort().map((w, k) => ({label: `Week of ${fmtDate(w)}`, tick: k % 2 === 0 ? dshort(w) : null, idx: weeks[w]}))};
  }
  // year: the 12 months ending with the anchor's month
  const end = new Date(Date.UTC(+a.slice(0, 4), +a.slice(5, 7) - 1, 1)), months = [];
  for (let k = 11; k >= 0; k--) { const d = new Date(end); d.setUTCMonth(d.getUTCMonth() - k); months.push(isoDay(d).slice(0, 7)); }
  const byMonth = {}; U.d.forEach((d, i) => (byMonth[d.slice(0, 7)] = byMonth[d.slice(0, 7)] || []).push(i));
  return {title: `${MON[+months[0].slice(5) - 1]} ${months[0].slice(0, 4)} – ${MON[+months[11].slice(5) - 1]} ${months[11].slice(0, 4)}`, per: "month",
          buckets: months.map(m => ({label: `${MON[+m.slice(5) - 1]} ${m.slice(0, 4)}`, tick: MON[+m.slice(5) - 1].slice(0, 1), idx: byMonth[m] || []}))};
}

function usageAgg(b, key) {
  const ok = b.idx.filter(i => U.known[i]);
  if (!ok.length) return null;
  if (key === "soc") { const v = ok.map(i => U.soc[i]).filter(x => x != null); return v.length ? v.reduce((a, x) => a + x, 0) / v.length : null; }
  return ok.reduce((a, i) => a + (U[key][i] || 0), 0);
}

function renderUsage() {
  if (!B || !B.slots) return;
  if (!U) { U = usageData(); uAnchor = U.lastKnown; }
  groups.usage = [];
  const G = usageBuckets(), bs = G.buckets;
  document.querySelectorAll("#uScale button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.s === uScale)));
  $("uPer").textContent = G.title;
  $("uSub").textContent = `Each bar is one ${G.per}. Hover to compare the same ${G.per} across all six.`;
  $("uPrev").disabled = step(-1) < U.first;   // the previous period ends before the data starts
  $("uNext").disabled = step(1) > U.last;
  const grid = $("uGrid");
  grid.innerHTML = UCARDS.map(c => `<div class="ucard"><div class="k">${c.title}</div><div class="v" id="uv-${c.key}"></div>` +
    `<div class="n" id="un-${c.key}"></div>${c.series.length > 1 ? `<div class="legend" id="ul-${c.key}"></div>` : ""}<div class="chart" id="uc-${c.key}"></div></div>`).join("");
  const kwh = v => v.toFixed(v < 10 ? 2 : 1) + " kWh";
  UCARDS.forEach(c => {
    const series = c.series.map(s => ({name: s.name, color: s.color, kind: s.kind,
      values: bs.map(b => { const v = usageAgg(b, s.key || c.key); return v == null ? null : +v.toFixed(3); }),
      fmt: c.unit === "£" ? gbp : c.unit === "%" ? v => Math.round(v) + "%" : kwh}));
    const all = series.flatMap(s => s.values).filter(v => v != null);
    let total;
    if (c.unit === "%") total = all.length ? Math.round(all.reduce((a, x) => a + x, 0) / all.length) + "%" : "–";
    else { const t = bs.reduce((a, b, i) => a + series.reduce((x, s) => x + (s.values[i] || 0), 0), 0);
           total = c.unit === "£" ? gbp(t) : (t >= 100 ? Math.round(t).toLocaleString("en-GB") : t.toFixed(1)) + " kWh"; }
    $("uv-" + c.key).textContent = all.length ? total : "no data";
    let note = c.sub;
    if (c.key === "imp" && all.length) { const pk = series[1].values.reduce((a, v) => a + (v || 0), 0), ch = series[0].values.reduce((a, v) => a + (v || 0), 0);
      // what those peak-rate units cost, from the actual half-hourly rates
      let pkCost = 0; bs.forEach(b => b.idx.forEach(i => { if (U.known[i]) pkCost += U.impPeak[i] * (B.slots.ir[i] || 0) / 100; }));
      note = ch + pk > 0 ? `${pk.toFixed(pk < 10 ? 1 : 0)} kWh (${Math.round(pk / (ch + pk) * 100)}%) at the peak rate, costing ${gbp(pkCost)}` : ""; }
    if (c.key === "cost" && all.length) { const t = series[0].values.reduce((a, v) => a + (v || 0), 0); note = t < 0 ? "a credit: you earned more than you paid" : "energy only, no standing charge"; }
    $("un-" + c.key).textContent = note;
    if (c.series.length > 1) legend("ul-" + c.key, c.series.map(s => ({name: s.name, color: cv(s.color)})));
    indexChart("uc-" + c.key, {labels: bs.map(b => b.label), height: 130, group: "usage", aria: `${c.title}, ${G.title}`,
      yMax: c.unit === "%" ? 100 : undefined, series, xTicks: i => bs[i].tick, tipTitle: i => bs[i].label,
      onClick: uScale === "day" ? null : i => { const first = bs[i].idx.find(j => U.known[j]); if (first == null) return;
        uAnchor = U.d[first]; uScale = {week: "day", month: "day", quarter: "week", year: "month"}[uScale]; renderUsage(); }});
  });
}
function step(dir) {
  const a = uAnchor;
  if (uScale === "day") return addDays(a, dir);
  if (uScale === "week") return addDays(a, 7 * dir);
  const d = new Date(Date.UTC(+a.slice(0, 4), +a.slice(5, 7) - 1, 1));
  d.setUTCMonth(d.getUTCMonth() + dir * ({month: 1, quarter: 3, year: 12}[uScale]));
  const s = isoDay(d);
  return dir > 0 ? s : addDays(isoDay(new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 1))), -1);
}
function setupUsage() {
  document.querySelectorAll("#uScale button").forEach(b => b.addEventListener("click", () => { uScale = b.dataset.s; renderUsage(); }));
  $("uPrev").addEventListener("click", () => { const s = step(-1); if (s >= U.first) { uAnchor = s; renderUsage(); } });
  $("uNext").addEventListener("click", () => { const s = step(1); if (s <= U.last) { uAnchor = s; renderUsage(); } });
}

function renderMoney() {
  const R = B.results, k = B.annual_k, a = R.actual, AX = B.axle || {};
  const imp = a.import_gbp * k, exp = a.export_gbp * k, sc = B.standing_gbp * k, ax = (AX.earned_in_period || 0) * k;
  const net = imp + sc - exp - ax;
  const fx = (R.seasonal_axle.energy_gbp - a.energy_gbp) * k;  // change with the recommended settings (negative = better)
  const axDays = AX.first ? (new Date(AX.last) - new Date(AX.first)) / 864e5 + 1 : 0;
  const axFull = axDays ? AX.all_earned / axDays * 365 : 0;
  const money = v => (v < 0 ? "−£" : "£") + Math.abs(Math.round(v)).toLocaleString("en-GB");
  $("bMoneySub").textContent = `${fmtDate(B.period[0])} – ${fmtDate(B.period[1])}` + (B.known_days < B.days ? `, ${B.known_days} days scaled to a year` : "") +
    ". Money out is positive, money in is negative.";
  const rows = [
    ["Electricity bought", `${Math.round(a.import_kwh * k).toLocaleString("en-GB")} kWh, EV charging included`, money(imp)],
    ["Standing charge", "", money(sc)],
    ["Export earnings (Octopus)", `${Math.round(a.export_kwh * k).toLocaleString("en-GB")} kWh`, money(-exp)],
    ["Axle VPP payments", AX.first ? `${(AX.events || []).length} events since ${fmtDate(AX.first)}` : "none recorded", money(-ax)],
    [`<b>Net: ${net < 0 ? "in credit" : "to pay"}</b>`, "", `<b>${money(net)}</b>`],
    ["With the recommended settings", "100% to 05:30, seasonal export floor, same Axle", money(net + fx)],
  ];
  if (axFull > ax + 1) rows.push(["…and a full year of Axle", `at the rate since joining (${money(-axFull)}/yr)`, money(net + fx + ax - axFull)]);
  table("bMoney", ["", "", "£ per year"], rows);
  $("bMoneyNotes").innerHTML = [
    `The EV's charging is in the electricity bought, so this covers running the house and the car.`,
    AX.first ? `Axle payments start on ${fmtDate(AX.first)}, so this year includes only part of a year of Axle.` : ``,
    `Running costs only: the cost of buying the solar, battery and inverters, and their wear, is not included.`,
  ].filter(Boolean).map(t => `<li>${t}</li>`).join("");
}

function renderAxle() {
  const AX = B.axle || {}, ev = AX.events || [];
  if (!AX.all_events) { $("bAxleCard").hidden = true; return; }
  $("bAxleCard").hidden = false;
  $("bAxleSub").textContent = `From the event list in your Axle app: ${AX.all_events} events between ${fmtDate(AX.first)} and ${fmtDate(AX.last)}, paying ${gbp(AX.all_earned)}. ` +
    `Payouts don't follow the energy exported (some events with no export paid over £5), so Axle appears to pay against a baseline of your expected use; they are shown here as paid, on top of your Octopus bill.`;
  const days = (new Date(AX.last) - new Date(AX.first)) / 864e5 + 1;
  const tiles = [
    ["Axle payments in the year", gbp(AX.earned_in_period), `${ev.length} events, all on top of your bill`],
    ["Rate since joining", gbp0(AX.all_earned / days * 365) + "/yr", `${AX.all_events} events over ${Math.round(days)} days`],
    ["Bill including Axle", gbp0(B.results.actual.annual_bill_gbp - AX.earned_in_period * B.annual_k), "per year, after Axle payments"],
    ["At risk with the new settings", gbp(AX.at_risk_gbp), `${AX.at_risk_events} evening events, unless you keep a reserve`],
  ];
  $("bAxleTiles").innerHTML = tiles.map(t => `<div class="tile"><div class="l">${t[0]}</div><div class="v">${t[1]}</div><div class="n">${t[2]}</div></div>`).join("");
  const pct0 = v => v == null ? "–" : Math.round(v) + "%";
  table("bAxleTable", ["Event", "Axle paid", "Grid during event", "From battery", "Battery before → after", "Export earned", "With the new settings"],
    ev.slice().reverse().map(r => [`${dow(r.date)} ${fmtDate(r.date)}, ${r.start}–${r.end}`, gbp(r.earned),
      r.type === "export" ? `exported ${n1(r.export_kwh)} kWh` : r.type === "import" ? `imported ${n1(r.import_kwh)} kWh` : "about zero",
      n1(r.batt_kwh) + " kWh", `${pct0(r.soc_start)} → ${pct0(r.soc_end)}`, gbp(r.flux_gbp),
      r.at_risk ? `battery at ${pct0(r.fixed_soc_start)}: <b>keep a reserve</b>` : `battery at ${pct0(r.fixed_soc_start)}`]));
}
const RAMP = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"];
function renderHeat() {
  const Hm = B.heat, host = $("bHeat"); host.innerHTML = "";
  if (!Hm.months.length) return;
  const W = host.clientWidth || 700, lw = 64, cols = Hm.hours.length, cw = (W - lw) / cols, rh = 18;
  const H = Hm.months.length * (rh + 2) + 20;
  const svg = el("svg", {width: W, height: H, role: "img", "aria-label": "Peak-rate import by month and time of day"}, host);
  const max = Math.max(0.01, ...Hm.values.flat());
  const dark = getComputedStyle(root).colorScheme === "dark";
  const ramp = dark ? RAMP.slice().reverse() : RAMP;  // more = further from the surface, in both themes
  const col = v => v <= 0.005 ? cv("--grid") : ramp[Math.min(ramp.length - 1, Math.floor(v / max * ramp.length))];
  Hm.months.forEach((m, r) => {
    const t = el("text", {x: 0, y: r * (rh + 2) + 13, class: "tick"}, svg); t.textContent = monthName(m);
    Hm.values[r].forEach((v, c) => {
      const rect = el("rect", {x: lw + c * cw, y: r * (rh + 2), width: Math.max(1, cw - 1), height: rh, rx: 2, fill: col(v)}, svg);
      rect.addEventListener("mousemove", ev => showTip(`<div class="t">${monthName(m)}, ${Hm.hours[c]}</div>` + tipRow(null, "Peak-rate import", v.toFixed(2) + " kWh/day"), ev));
      rect.addEventListener("mouseleave", hideTip);
    });
  });
  Hm.hours.forEach((h, c) => { if (h.endsWith(":00") && +h.slice(0, 2) % 3 === 0) {
    const t = el("text", {x: lw + c * cw, y: H - 4, class: "tick"}, svg); t.textContent = h; } });
  $("bHeatScale").innerHTML = `0 <span class="bar" style="background:linear-gradient(90deg,${ramp.join(",")})"></span> ${max.toFixed(2)} kWh per day`;
}

function renderBDay() {
  const Dy = B.daily, S = B.slots, day = Dy.date[bDay];
  $("bDaySel").value = String(bDay);
  const idx = []; S.t.forEach((t, i) => { if (t.startsWith(day)) idx.push(i); });
  const pick = a => idx.map(i => a[i]);
  const labels = pick(S.t).map(t => t.slice(11));
  const xt = i => labels[i].endsWith(":00") && +labels[i].slice(0, 2) % 3 === 0 ? labels[i] : null;
  const tt = i => `${fmtDate(day)} ${labels[i]}`;
  const kw = v => v.toFixed(2) + " kW";
  $("bDaySum").textContent = `Actual ${gbp(Dy.actual[bDay])} · best possible ${gbp(Dy.optimum[bDay])} · automatic ${gbp(Dy.dynamic[bDay])}`;
  groups.bday = [];
  legend("bpL1", [{name: "Actual", color: cv("--s7"), line: true}, {name: "Best plan", color: cv("--s1"), line: true}, {name: "Automatic", color: cv("--s3"), line: true}]);
  indexChart("bp1", {labels, height: 130, yMax: 100, group: "bday", xTicks: xt, tipTitle: tt, aria: "Battery charge",
    series: [{name: "Actual", color: "--s7", values: pick(S.soc), fmt: v => v.toFixed(0) + "%"},
             {name: "Best plan", color: "--s1", values: pick(S.soc_opt), fmt: v => v.toFixed(0) + "%"},
             {name: "Automatic", color: "--s3", values: pick(S.soc_dyn), fmt: v => v.toFixed(0) + "%"}]});
  legend("bpL2", [{name: "Import, actual", color: cv("--s7"), line: true}, {name: "Import, best plan", color: cv("--s1"), line: true},
    {name: "Export, actual", color: cv("--s5"), line: true}, {name: "Export, best plan", color: cv("--s2"), line: true}]);
  indexChart("bp2", {labels, height: 150, group: "bday", xTicks: xt, tipTitle: tt, aria: "Grid import and export",
    series: [{name: "Import, actual", color: "--s7", values: pick(S.imp), fmt: kw}, {name: "Import, best plan", color: "--s1", values: pick(S.imp_opt), fmt: kw},
             {name: "Export, actual", color: "--s5", values: pick(S.exp), fmt: kw}, {name: "Export, best plan", color: "--s2", values: pick(S.exp_opt), fmt: kw}]});
  legend("bpL3", [{name: "Home use (incl. EV)", color: cv("--s6"), line: true}, {name: "Solar", color: cv("--s4"), line: true}]);
  indexChart("bp3", {labels, height: 120, group: "bday", xTicks: xt, tipTitle: tt, aria: "Home use and solar",
    series: [{name: "Home use", color: "--s6", values: pick(S.load), fmt: kw}, {name: "Solar", color: "--s4", values: pick(S.solar), fmt: kw}]});
  legend("bpL4", [{name: "Import", color: cv("--s7"), line: true}, {name: "Export", color: cv("--s5"), line: true}]);
  indexChart("bp4", {labels, height: 100, group: "bday", xTicks: xt, tipTitle: tt, aria: "Import and export rates",
    series: [{name: "Import", color: "--s7", kind: "step", values: pick(S.ir), fmt: v => v.toFixed(2) + "p"},
             {name: "Export", color: "--s5", kind: "step", values: pick(S.er), fmt: v => v.toFixed(2) + "p"}]});
}

function setupBDay() {
  if (!B || !B.known_days) return;
  const Dy = B.daily;
  $("bDaySel").innerHTML = Dy.date.map((d, i) => `<option value="${i}">${dow(d)} ${fmtDate(d)}</option>`).join("");
  let best = 0; Dy.date.forEach((d, i) => { if (Dy.actual[i] - Dy.optimum[i] > Dy.actual[best] - Dy.optimum[best]) best = i; });
  bDay = best;
  $("bDaySel").addEventListener("change", e => { bDay = +e.target.value; renderBDay(); });
  $("bPrev").addEventListener("click", () => { bDay = Math.max(0, bDay - 1); renderBDay(); });
  $("bNext").addEventListener("click", () => { bDay = Math.min(Dy.date.length - 1, bDay + 1); renderBDay(); });
}

function renderBNotes() {
  const c = B.current, BT = B.battery || {}, OV = B.overrides || [];
  const items = [
    `Home use each half-hour comes from your Octopus meter plus ${INV}'s solar and battery flows (import − export + solar + battery discharge − battery charge). This includes the EV, which ${INV}'s own home-use figure leaves out.`,
    `The battery model uses ${n1(BT.capacity_kwh)} kWh of usable capacity, ${Math.round(BT.round_trip_eff * 100)}% round trip, ${n1(BT.max_charge_kw)} kW charge, ${n1(BT.max_discharge_kw)} kW discharge and ${n1(BT.export_kw)} kW export, never below ${BT.min_soc_pct}% (all set in config; calibrate them against your own readings). Your settings changed through the year, so the replay uses what the data shows each month (table under <i>What to change</i>); it gives a yearly energy cost ${(B.calibration * 100).toFixed(1)}% from your real one.`,
    `Strategies: <b>best fixed settings</b> tries every overnight target (60–100%) and forced-export floor (off, 60, 40, 20, 4%) and picks the cheapest for each month. <b>Automatic</b> decides each night from the previous 7 days, with no foresight. <b>Best possible</b> plans every half-hour knowing the whole year in advance: a ceiling, not a target.`,
    `Rates are your actual import and export rates from the Octopus API` + (OV.length ? `, except where Octopus doesn't publish them; for those the rates are set in config: ` + OV.map(o => `${esc(o.from)}${o.to ? "–" + esc(o.to) : " onwards"}: ${o.cheap}p / ${o.peak}p (${esc(o.source)})`).join("; ") : "") + `. Standing charge is included in the yearly bill. "No solar or battery" means the same home use bought at your import rates.`,
    `Battery levels between measured readings are rebuilt from the energy flows and can drift by 15–20 points over weeks, so "last year (approx.)" settings and the battery charts are approximate. Savings don't depend on them: they compare your meter bill with simulations.`,
    `Axle VPP payments come from the event list in your Axle app (saved in data/axle_events.csv; paste newer events there). They are not in the Octopus bill or the strategy costs; the "at risk" check uses the battery level the best fixed settings would have left at each event's start.`,
    `Not included: any change in how the battery ages with more cycling (charging to 100% every night does add wear).`,
  ];
  $("bNotes").innerHTML = items.map(t => `<li>${t}</li>`).join("");
}

// tabs (hash-addressable: #battery)
let tab = location.hash === "#turbine" ? "turbine" : "battery";  // Battery & tariff is the main tab
function showTab(t) {
  tab = t;
  ["battery", "turbine"].forEach(x => { $("tab-" + x).hidden = x !== t; $("t-" + x).setAttribute("aria-selected", String(x === t)); });
  if (location.hash !== "#" + t) { try { history.replaceState(null, "", "#" + t); } catch (e) { /* frame may forbid it */ } }
  renderAll();
}
["battery", "turbine"].forEach(x => $("t-" + x).addEventListener("click", () => showTab(x)));
addEventListener("hashchange", () => { const t = location.hash === "#turbine" ? "turbine" : "battery"; if (t !== tab) showTab(t); });

function renderAll() {
  renderTop();
  if (tab === "turbine") { renderSeg(); renderCases(); renderSens(); renderMonthly(); renderRose(); renderDaily(); renderDay(); renderNotes(); }
  else renderBattery();
}
// redraw when the OS theme or the host's data-theme changes (charts read colours at draw time)
const themeObs = new MutationObserver(renderAll);
themeObs.observe(document.documentElement, {attributes: true, attributeFilter: ["data-theme"]});
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", renderAll);
let rz; addEventListener("resize", () => { clearTimeout(rz); rz = setTimeout(renderAll, 120); });
setupDay(); setupBDay(); if (B && B.slots) { U = usageData(); uAnchor = U.lastKnown; setupUsage(); } showTab(tab);
</script>
</body>
</html>
"""
