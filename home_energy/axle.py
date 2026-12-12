"""Axle VPP: the next announced event (Axle's Home Assistant API, needs AXLE_TOKEN).

Used by the Axle guard and by the Nest Hub page. Axle calls don't touch any inverter API.
"""
from __future__ import annotations

import pandas as pd
import requests

AXLE_URL = "https://api.axle.energy/vpp/home-assistant/event"


def next_event(token: str, tz: str) -> dict | None:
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

    def to_local(s):
        t = pd.Timestamp(s)
        return (t.tz_convert(tz) if t.tzinfo else t.tz_localize(tz)).to_pydatetime()

    return {"start": to_local(j["start_time"]), "end": to_local(j["end_time"]),
            "direction": (j.get("import_export") or "").lower(), "updated": j.get("updated_at")}
