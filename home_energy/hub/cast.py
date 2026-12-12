"""Keeps the page on a Google Nest Hub (any Chromecast with a screen), using catt.

Run once a minute (systemd timer). Each run:
  - quiet hours ([hub] quiet_start-quiet_end): take the page off the Hub if it is ours, else nothing;
  - the Hub is showing something else (YouTube, Spotify, a timer...): leave it alone;
  - the Hub has been idle for [hub] recast_after_idle_s (e.g. after "Hey Google" ended the
    page): cast the page again.
`touch <instance>/data/hub/cast.off` pauses casting.
"""
from __future__ import annotations

import ipaddress
import json
import socket
import subprocess
import sys
from datetime import time as dtime
from pathlib import Path

import pandas as pd

from ..config import DATA, load_config, parse_hhmm

DASHCAST = "84912283"          # the receiver app catt's cast_site uses
IDLE_APPS = {None, "", "E8C28D3C"}  # nothing, or the Hub's own ambient screen ("Backdrop")
STATE = DATA / "hub" / "cast.json"
OFF = DATA / "hub" / "cast.off"


def in_quiet(now: dtime, start: str, end: str) -> bool:
    if not start or not end or start == end:
        return False
    a, b = parse_hhmm(start), parse_hhmm(end)
    return (now >= a or now < b) if a > b else (a <= now < b)


def decide(status: dict | None, quiet: bool, idle_for_s: float | None, wait_s: float) -> str:
    """'cast', 'stop' or 'leave'. status None = the Hub wasn't found."""
    if status is None:
        return "leave"
    ours = status.get("app_id") == DASHCAST or (status.get("display_name") or "").lower() == "dashcast"
    idle = status.get("app_id") in IDLE_APPS   # not pychromecast's is_idle: a Hub can report
                                               # "inactive input" while another app is playing
    if quiet:
        return "stop" if ours else "leave"
    if ours or not idle:
        return "leave"
    return "cast" if idle_for_s is not None and idle_for_s >= wait_s else "leave"


def page_url(cfg: dict) -> str:
    h = cfg["hub"]
    if h.get("cast_url"):
        return h["cast_url"]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 80))      # picks the LAN interface; sends nothing
        ip = s.getsockname()[0]
    return f"http://{ip}:{int(h.get('port', 8080))}/"


def _is_ip(s: str) -> bool:
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


def hub_status(device: str, timeout: float = 10) -> dict | None:
    """What the Hub is showing, via pychromecast (installed with catt)."""
    import pychromecast
    if _is_ip(device):
        casts, browser = pychromecast.get_listed_chromecasts(known_hosts=[device], discovery_timeout=timeout)
        casts = [c for c in casts if getattr(c.cast_info, "host", None) == device] or casts[:0]
    else:
        casts, browser = pychromecast.get_listed_chromecasts(friendly_names=[device], discovery_timeout=timeout)
    try:
        if not casts:
            return None
        cc = casts[0]
        cc.wait(timeout=timeout)
        st = cc.status
        return {"app_id": getattr(st, "app_id", None), "display_name": getattr(st, "display_name", None)}
    finally:
        try:
            browser.stop_discovery()
        except Exception:  # noqa: BLE001
            pass


def catt(device: str, *args: str) -> int:
    exe = Path(sys.executable).with_name("catt")
    cmd = [str(exe) if exe.exists() else "catt", "-d", device, *args]
    return subprocess.run(cmd, timeout=60, capture_output=True).returncode


def _load() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _save(st: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st))


def check_once(cfg: dict | None = None, status_fn=hub_status, run=catt, now=None) -> str:
    cfg = cfg or load_config()
    h = cfg["hub"]
    device = h.get("cast_device") or ""
    if not device:
        print("set [hub] cast_device to your Hub's name (python -m home_energy.hub devices)")
        return "leave"
    if OFF.exists():
        return "leave"
    now = now or pd.Timestamp.now(tz=cfg["site"]["timezone"])
    quiet = in_quiet(now.time(), h.get("quiet_start", ""), h.get("quiet_end", ""))
    try:
        status = status_fn(device)
    except Exception as e:  # noqa: BLE001
        print(f"couldn't reach {device}: {type(e).__name__}")
        return "leave"
    st = _load()
    ours = status and (status.get("app_id") == DASHCAST)
    idle = status and status.get("app_id") in IDLE_APPS and not ours
    if idle:
        st.setdefault("idle_since", now.timestamp())
    else:
        st.pop("idle_since", None)
    idle_for = now.timestamp() - st["idle_since"] if "idle_since" in st else None
    action = decide(status, quiet, idle_for, float(h.get("recast_after_idle_s", 120)))
    if action == "cast":
        rc = run(device, "cast_site", page_url(cfg))
        print(f"cast the page to {device}" + ("" if rc == 0 else f" (catt exit {rc})"))
        st.pop("idle_since", None)
    elif action == "stop":
        run(device, "stop")
        print(f"quiet hours: took the page off {device}")
    _save(st)
    return action
