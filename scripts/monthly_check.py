"""Monthly check: read the latest report data and write output/monthly_check.md.

Flags what needs the user's attention: the data refresh, tariff changes, rates that are assumed
rather than published, settings that drift from the recommendation, the twice-yearly floor switch,
Axle events not yet added, and how the last month went. Read-only: changes nothing anywhere.
"""
from __future__ import annotations

import csv
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # the project folder, wherever it is checked out
sys.path.insert(0, str(ROOT))
from home_energy.config import DATA, OUTPUT, load_config  # noqa: E402

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def mname(m: str) -> str:
    y, mm = m.split("-")
    return f"{MONTHS[int(mm) - 1]} {y}"


def measured_days(cfg, offsets=(1, 8)):
    """Measured battery readings for a couple of recent days, through the inverter plug-in:
    [(date, [(HH:MM, SOC %)])]. GivEnergy: 1 call per day unless cached."""
    from datetime import timedelta
    from home_energy import inverters
    from home_energy.config import load_secrets
    from home_energy.http import FetchError
    inv = inverters.get(cfg, load_secrets(), allow_fetch=True)
    res = []
    for off in offsets:
        d = date.today() - timedelta(days=off)
        try:
            res.append((d, inv.day_soc(d)))
        except FetchError as e:
            print(f"measured readings for {d}: {e}")
    return res


def money(v: float, dp: int = 2) -> str:
    """£40.38, −£169: the sign before the pound sign, a real minus."""
    s = f"£{abs(v):,.{dp}f}"
    return ("−" + s) if round(v, dp) < 0 else s


def main() -> int:
    cfg = load_config()
    html = (OUTPUT / "report.html").read_text(encoding="utf-8")
    D = json.loads(re.search(r"const D = (\{.*?\});\nconst \$", html, re.S).group(1))
    B = D.get("batt") or {}
    today = date.today()
    actions, tiles = [], []
    data_lines, month_lines, year_lines = [], [], []
    month_label = today.strftime("%B %Y")

    # 1. the data refresh
    logs = sorted(OUTPUT.glob("scheduled_*.log"))
    if logs:
        txt = logs[-1].read_text(errors="replace")
        ok = "exit status: 0" in txt
        warns = [l.strip().lstrip("! ").strip() for l in txt.splitlines() if l.strip().startswith("!")]
        data_lines.append(f"Monthly data refresh: {'completed' if ok else 'FAILED'}"
                          + (f", with warnings: {'; '.join(warns[:3])}" if warns else "") + ".")
        if not ok or warns:
            actions.append("The monthly data refresh failed or reported GivEnergy problems (see Data below).")
    if not B.get("known_days"):
        data_lines.append("Battery & tariff data: none available.")
        actions.append("The Battery & tariff analysis has no data: check the GivEnergy fetch.")
    else:
        kd, nd = B["known_days"], B["days"]
        data_lines.append(f"{kd} of {nd} days have complete data ({B['period'][0]} to {B['period'][1]}).")
        tiles.append({"label": "Days of data", "value": f"{kd} / {nd}", "state": "ok" if kd >= nd - 10 else "warn"})

    if B.get("known_days"):
        mon = {r["month"]: r for r in B["monthly"]}
        months = sorted(mon)
        cur_m = today.strftime("%Y-%m")
        last = [m for m in months if m < cur_m]
        lm = last[-1] if last else months[-1]
        prev = last[-2] if len(last) > 1 else None
        r = mon[lm]
        month_label = mname(lm)
        credit = " (a credit)" if r["actual"] < 0 else ""
        month_lines.append(f"Energy cost {money(r['actual'])}{credit}. With the recommended settings the model gives "
                           f"{money(r['seasonal_axle'])}; with your current settings {money(r['current'])}.")
        tiles.append({"label": f"Energy cost, {MONTHS[int(lm[5:]) - 1]}", "value": money(r["actual"]), "state": "ok"})
        # 2. tariffs
        rb, rs = B.get("rates_by_month", {}), B.get("rate_sources", {})
        if lm in rb:
            x = rb[lm]
            src = {"api": "Octopus", "bill": "your bill", "assumed": "assumed", "config": "assumed"}.get(rs.get(lm), "?")
            month_lines.append(f"Rates: import {x['cheap']:.2f}p cheap, {x['peak']:.2f}p peak; export {x['export_peak']:.2f}p "
                               f"at the 16:00–19:00 peak, {x['export_day']:.2f}p in the day (source: {src}).")
            tiles.append({"label": "Peak import rate", "value": f"{x['peak']:.2f}p", "state": "ok"})
            if prev and prev in rb:
                y = rb[prev]
                names = {"cheap": "cheap import", "peak": "peak import", "export_peak": "peak export", "export_day": "day export"}
                changed = [k for k in names if abs(x[k] - y[k]) > 0.1]
                if changed:
                    month_lines.append(f"Rates changed from {mname(prev)}: "
                                       + ", ".join(f"{names[k]} {y[k]:.2f}p → {x[k]:.2f}p" for k in changed) + ".")
                    actions.append("Your rates changed: ask Claude to re-check the export floors and window against the new prices.")
            if rs.get(lm) in ("assumed", "config"):
                actions.append(f"Import rates for {mname(lm)} are assumed (Octopus doesn't publish them for your tariff): "
                               "paste that month's bill rates so they can be added.")
        # 3. settings check from MEASURED battery readings (rebuilt levels drift too much)
        sea, now = B.get("seasonal", {}), B.get("now", {})
        want = lambda d: sea.get("summer_floor") if d.month in sea.get("summer_months", []) else sea.get("winter_floor")
        first_measured = True
        for d, socs in measured_days(cfg):
            if not socs:
                continue
            at = lambda hm: next((v for t, v in socs if t >= hm), None)
            s0530, s1900 = at("05:30"), at("19:00")
            low_eve = min((v for t, v in socs if "17:00" <= t <= "19:30"), default=None)
            month_lines.append(f"Battery on {d:%a} {d.day} {d:%b} (measured): {s0530:.0f}% at 05:30, {s1900:.0f}% at 19:00.")
            if first_measured and s0530 is not None:
                tiles.append({"label": "Battery at 05:30", "value": f"{s0530:.0f}%", "state": "ok" if s0530 >= 97 else "warn"})
                first_measured = False
            if s0530 is not None and s0530 < 97:
                actions.append(f"The battery was only {s0530:.0f}% at 05:30 on {d.day} {d:%b} (measured): check the "
                               "overnight charge target is 100% and the window is 23:30–05:30.")
            w = want(d)
            if low_eve is not None and w and low_eve < w - 8:
                actions.append(f"On {d.day} {d:%b} the battery went down to {low_eve:.0f}% during the export window; "
                               f"the floor for this season is {w}% (measured).")
        if now.get("end", "19:00") > "19:00":
            actions.append(f"Forced export ends at {now['end']}: set it to end at 19:00, when the Flux peak ends.")
        # 4. seasonal switch (runs on the 2nd: remind in the month before, and in the month itself)
        sm = sea.get("summer_months", [4, 5, 6, 7, 8, 9])
        first_summer, first_winter = min(sm), max(sm) % 12 + 1
        floor_for = lambda month: sea.get("summer_floor") if month in sm else sea.get("winter_floor")
        nxt = today.month % 12 + 1
        if today.month in (first_summer, first_winter):
            actions.append(f"New season this month: the forced-export floor should now be {floor_for(today.month)}%.")
        elif nxt in (first_summer, first_winter):
            actions.append(f"From 1 {MONTHS[nxt - 1]}: change the forced-export floor to {floor_for(nxt)}%.")
        # 5. Axle
        p = DATA / "axle_events.csv"
        if cfg.get("vpp", {}).get("provider") == "axle" and p.exists():
            rows = list(csv.DictReader(open(p)))
            lastev = max((x["date"] for x in rows), default=None)
            data_lines.append(f"Axle events recorded: {len(rows)}, the latest on {lastev}.")
            if not lastev or (today - date.fromisoformat(lastev)).days > 30:
                actions.append("No Axle events added for over a month: paste the latest from the Axle app "
                               "(they go in data/axle_events.csv).")
        ax = B.get("axle") or {}
        lm_events = [e for e in ax.get("events", []) if e["date"].startswith(lm)]
        paid = sum(e["earned"] for e in lm_events)
        risk = [e for e in lm_events if e.get("at_risk")]
        month_lines.append(f"Axle: {len(lm_events)} event{'s' if len(lm_events) != 1 else ''}, paid {money(paid)}"
                           + (f"; {len(risk)} would have found the battery low with the recommended floor" if risk else "") + ".")
        tiles.append({"label": f"Axle paid, {MONTHS[int(lm[5:]) - 1]}", "value": money(paid), "state": "ok"})
        # Axle guard activity in the last month
        gl = OUTPUT / "axle_guard.log"
        guard_state, guard_value = "ok", "running"
        if gl.exists():
            since = (today - __import__("datetime").timedelta(days=31)).isoformat()
            lines = [l.strip() for l in gl.read_text().splitlines() if l[:10] >= since]
            paused = [l for l in lines if "switched OFF" in l or "would switch forced export OFF" in l]
            fails = [l for l in lines if "FAILED" in l or "could not" in l or "rejected" in l]
            dry = any("[dry run]" in l for l in lines)
            month_lines.append(f"Axle guard: forced export {'would have been' if dry else 'was'} paused on "
                               f"{len(paused)} event day{'s' if len(paused) != 1 else ''}"
                               + (" (dry run: nothing written)" if dry else "") + (f"; {len(fails)} problem(s)" if fails else "") + ".")
            guard_value = f"{len(paused)} paused" if paused else "no events"
            if fails:
                guard_state, guard_value = "bad", f"{len(fails)} problem{'s' if len(fails) != 1 else ''}"
            for f_ in fails[:3]:
                actions.append(f"Axle guard problem: {f_[17:] if len(f_) > 17 else f_}")
            if any("no AXLE_TOKEN" in l for l in lines):
                actions.append("The Axle guard has no token: add AXLE_TOKEN to .env (Axle app → Account → Settings → Home Assistant).")
        tiles.append({"label": "Axle guard", "value": guard_value, "state": guard_state})
        # 6. the rolling year
        R, k = B["results"], B["annual_k"]
        bill = R["actual"]["annual_bill_gbp"]
        saving = (R["current"]["energy_gbp"] - R["seasonal_axle"]["energy_gbp"]) * k
        year_lines.append(f"Your electricity bill over the last 12 months: {money(bill, 0)} a year"
                          + (" (a net credit)" if bill < 0 else "") + ", including standing charges.")
        year_lines.append(f"The recommended settings would save about {money(saving, 0)} a year over your current ones.")
        year_lines.append(f"Model check: replaying last year's behaviour comes within {abs(B['calibration']) * 100:.1f}% of the real bill.")
        tiles.append({"label": "Bill, last 12 months", "value": money(bill, 0), "state": "ok"})
        tiles.append({"label": "Saving still available", "value": f"{money(saving, 0)}/yr", "state": "warn" if saving >= 25 else "ok"})

    url = (cfg.get("report") or {}).get("url")
    sections = [(month_label, month_lines), ("The last 12 months", year_lines), ("Data", data_lines)]
    model = {"month": month_label, "actions": actions, "tiles": tiles,
             "sections": [(t, l) for t, l in sections if l], "url": url}

    from home_energy import mail_html
    body_text = mail_html.text(model)
    path = OUTPUT / "monthly_check.md"
    path.write_text(body_text + "\n")
    (OUTPUT / "monthly_check.html").write_text(mail_html.email_html(model))
    print(f"Monthly check written: {path} ({len(actions)} action(s))")
    if "--publish" in sys.argv:  # copy the report to [report] publish_dir, if set
        pub = (cfg.get("report") or {}).get("publish_dir")
        if pub and Path(pub).is_dir():
            import shutil
            tmp = Path(pub) / "index.html.tmp"
            shutil.copyfile(OUTPUT / "report.html", tmp)
            tmp.replace(Path(pub) / "index.html")
            print(f"report published to {pub}")
        else:
            print("report not published (no publish folder here)")
    if "--email" in sys.argv:
        from home_energy import notify
        from home_energy.config import load_secrets
        subject = mail_html.subject(model)
        if "--test" in sys.argv:
            subject = "[Test] " + subject
        mid = notify.send(load_secrets(), subject, body_text, html=mail_html.email_html(model))
        print(f"email {'sent' if mid else 'not sent (Resend not configured or failed)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
