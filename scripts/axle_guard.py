"""Axle event guard: keep the battery full for evening Axle export events.

Every 30 minutes (launchd): ask Axle for the next announced event. On the day of an EXPORT event
starting at or after `evening_from`, switch off forced export ("Enable DC Discharge" on the inverter
that holds the schedule) so the battery goes into the event full (Axle pays £1/kWh, Flux ~30p),
then switch it back on after the event. Touches that one setting only, and only if it was on.

Safeguards: dry-run until config says otherwise; the original value is saved before any change
and restored; every write is read back; a hard cap on GivEnergy calls per day (on top of the shared
GivEnergy daily ledger); `touch data/axle_guard.off` stops it; everything is logged to output/axle_guard.log
and shown as a macOS notification.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # the project folder, wherever it is checked out
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402
import requests  # noqa: E402

from home_energy import notify as mail  # noqa: E402
from home_energy.config import load_config, load_secrets  # noqa: E402
from home_energy.http import FetchError  # noqa: E402

from home_energy.config import DATA, OUTPUT  # noqa: E402  (the instance folder)

STATE = DATA / "axle_guard_state.json"
OFF = DATA / "axle_guard.off"
LOG = OUTPUT / "axle_guard.log"
AXLE_URL = "https://api.axle.energy/vpp/home-assistant/event"


def now_local(tz: str) -> datetime:
    fake = os.environ.get("AXLE_GUARD_NOW")  # tests only
    return pd.Timestamp(fake).tz_convert(tz).to_pydatetime() if fake else pd.Timestamp.now(tz=tz).to_pydatetime()


def log(msg: str, tz: str) -> None:
    line = f"{now_local(tz):%Y-%m-%d %H:%M} {msg}"
    print(line)
    LOG.parent.mkdir(exist_ok=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


SECRETS = None  # set in main(); used for email


def notify(title: str, msg: str) -> None:
    """Email (via Resend, if configured) and, on a Mac, a desktop notification."""
    if os.environ.get("AXLE_GUARD_NOW"):
        return
    if SECRETS is not None:
        mail.send(SECRETS, f"{title}: {msg[:80]}", f"{msg}\n\nLog: {LOG}")
    try:
        subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "{title}"'],
                       timeout=10, check=False, capture_output=True)
    except Exception:
        pass


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (FileNotFoundError, ValueError):
        return {"active": None, "handled": [], "calls": {"date": "", "n": 0}, "history": []}


def save_state(st: dict) -> None:
    STATE.parent.mkdir(exist_ok=True)
    st["handled"] = st["handled"][-50:]
    st["history"] = st["history"][-100:]
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1, default=str))
    tmp.replace(STATE)


def axle_next_event(token: str, tz: str) -> dict | None:
    """The next announced Axle event, times in local time, or None."""
    r = requests.get(AXLE_URL, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}, timeout=30)
    if r.status_code in (401, 403):
        raise PermissionError(f"Axle rejected the token (HTTP {r.status_code})")
    if r.status_code == 204 or not r.content:
        return None
    r.raise_for_status()
    j = r.json() or {}
    if not j.get("start_time"):
        return None
    to_local = lambda s: pd.Timestamp(s).tz_convert(tz).to_pydatetime() if pd.Timestamp(s).tzinfo else pd.Timestamp(s).tz_localize(tz).to_pydatetime()
    return {"start": to_local(j["start_time"]), "end": to_local(j["end_time"]),
            "direction": (j.get("import_export") or "").lower(), "updated": j.get("updated_at")}


class Switch:
    """The plug-in's forced-export control, with this job's own per-day call cap."""

    def __init__(self, cfg, secrets, st: dict, today: str):
        from home_energy import inverters
        self.ctl = inverters.get(cfg, secrets, allow_fetch=True).forced_export()
        if self.ctl is None:
            raise RuntimeError(f'the "{cfg["inverter"]["provider"]}" inverter plug-in cannot control forced export')
        self.cap = cfg["axle_guard"]["max_calls_per_day"]
        if st["calls"].get("date") != today:
            st["calls"] = {"date": today, "n": 0}
        self.st = st

    def _count(self):
        if self.st["calls"]["n"] >= self.cap:
            raise RuntimeError(f"daily call cap ({self.cap}) reached")
        self.st["calls"]["n"] += 1

    def read(self):
        self._count()
        return self.ctl.read()

    def write(self, value) -> bool:
        self._count()
        return self.ctl.write(value)


def main() -> int:
    cfg = load_config()
    if (cfg.get("vpp") or {}).get("provider") != "axle":
        print("vpp.provider is not \"axle\": nothing to guard")
        return 0
    g, tz = cfg["axle_guard"], cfg["site"]["timezone"]
    if OFF.exists():
        return 0
    global SECRETS
    secrets = SECRETS = load_secrets()
    token = secrets.get("AXLE_TOKEN")
    if not token:
        flag = DATA / ".axle_guard_no_token"
        if not flag.exists() or flag.read_text() != now_local(tz).date().isoformat():  # log once a day
            log("no AXLE_TOKEN in .env: nothing to do", tz)
            flag.parent.mkdir(exist_ok=True); flag.write_text(now_local(tz).date().isoformat())
        return 0
    dry = bool(g.get("dry_run", True))
    tag = "[dry run] " if dry else ""
    st = load_state()
    now = now_local(tz)
    today = now.date().isoformat()
    sw = None

    # 1. restore forced export after an event we acted on
    act = st.get("active")
    if act:
        end = pd.Timestamp(act["end"]).to_pydatetime()
        restore_by = datetime.combine(pd.Timestamp(act["start"]).date(), time.fromisoformat(g["restore_by"]), tzinfo=end.tzinfo)
        if now >= min(end + timedelta(minutes=g["restore_minutes"]), max(restore_by, end)):
            if act.get("changed"):
                try:
                    if act.get("dry"):
                        log(f"{tag}would switch forced export back ON (event {act['start'][11:16]}-{act['end'][11:16]} over)", tz)
                        notify("Axle guard", f"[dry run] Would now switch forced export back ON: the Axle event {act['start'][11:16]}-{act['end'][11:16]} is over. Nothing was changed.")
                    else:
                        sw = sw or Switch(cfg, secrets, st, today)
                        sw.write(act["original"])
                        back = sw.read()
                        if back != act["original"]:
                            raise RuntimeError(f"read back {back!r}, expected {act['original']!r}")
                        log(f"forced export switched back ON after the Axle event ({back!r} confirmed)", tz)
                        notify("Axle guard", f"Forced export is back ON after the Axle event {act['start'][11:16]}-{act['end'][11:16]} (confirmed by reading the setting back).")
                except (FetchError, RuntimeError) as e:
                    log(f"RESTORE FAILED, will retry in 30 minutes: {e}", tz)
                    notify("Axle guard: action needed", "Could not switch forced export back on. Check the GivEnergy app.")
                    save_state(st)
                    return 1
            st["history"].append({**act, "restored": now.isoformat()})
            st["active"] = None

    # 2. look for an event to prepare for
    try:
        ev = axle_next_event(token, tz)
    except PermissionError as e:
        log(str(e), tz)
        notify("Axle guard: action needed", "Axle rejected the token. Generate a new one in the Axle app.")
        save_state(st)
        return 1
    except (requests.RequestException, ValueError) as e:
        log(f"Axle unavailable ({type(e).__name__}); will try again", tz)
        save_state(st)
        return 0
    if st.get("heartbeat") != today:  # one line a day so the log shows the guard is alive
        log(f"{tag}connected to Axle; next event: " + (f"{ev['direction']} {ev['start']:%a %d %b %H:%M}-{ev['end']:%H:%M}" if ev else "none announced"), tz)
        st["heartbeat"] = today
    if ev:
        key = f"{ev['start'].isoformat()}|{ev['direction']}"
        evening = ev["start"].time() >= time.fromisoformat(g["evening_from"])
        is_today = ev["start"].date() == now.date()
        if key not in st["handled"] and is_today and now < ev["end"]:
            span = f"{ev['start']:%H:%M}-{ev['end']:%H:%M}"
            if ev["direction"] != "export":
                log(f"Axle {ev['direction'] or 'unknown'} event today {span}: no action (only export events are handled)", tz)
                st["handled"].append(key)
            elif not evening:
                log(f"Axle export event today {span}: morning event, battery already full, no action", tz)
                st["handled"].append(key)
            elif st.get("active"):
                log(f"Axle export event today {span}: forced export already paused for an earlier event", tz)
            else:
                try:
                    sw = sw or Switch(cfg, secrets, st, today)
                    current = sw.read()
                    if current is True:
                        if dry:
                            log(f"{tag}Axle export event today {span}: would switch forced export OFF (it is on)", tz)
                        else:
                            sw.write(False)
                            back = sw.read()
                            if back is not False:
                                raise RuntimeError(f"read back {back!r}, expected False")
                            log(f"Axle export event today {span}: forced export switched OFF ({back!r} confirmed)", tz)
                        notify("Axle guard", (f"[dry run] Axle export event today {span}: would switch forced export OFF so the battery goes into the event full. Nothing was changed."
                                              if dry else f"Axle export event today {span}: forced export switched OFF so the battery goes into the event full (confirmed). It will be switched back on after the event."))
                        st["active"] = {"start": ev["start"].isoformat(), "end": ev["end"].isoformat(),
                                        "original": True, "changed": True, "dry": dry, "applied": now.isoformat()}
                    else:
                        log(f"Axle export event today {span}: forced export is already off ({current!r}), nothing to do", tz)
                        st["active"] = {"start": ev["start"].isoformat(), "end": ev["end"].isoformat(),
                                        "original": current, "changed": False, "dry": dry, "applied": now.isoformat()}
                    st["handled"].append(key)
                except (FetchError, RuntimeError) as e:
                    log(f"could not prepare for the Axle event {span}: {e}", tz)
                    notify("Axle guard: action needed", f"Axle event {span} today: could not pause forced export. Do it in the GivEnergy app.")
                    save_state(st)
                    return 1
        elif not is_today and key not in st["handled"] and st.get("announced") != key:
            log(f"Axle {ev['direction']} event announced for {ev['start']:%a %d %b %H:%M}-{ev['end']:%H:%M}", tz)
            st["announced"] = key
    save_state(st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
