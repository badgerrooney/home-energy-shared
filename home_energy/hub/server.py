"""Reads the inverter every [hub] poll_seconds and serves the page and its data on the LAN.

  GET /           the page (one small HTML file, no external files)
  GET /data.json  the latest snapshot
  GET /health     "ok" when the last reading is recent (for checks)
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pandas as pd

from .. import axle
from ..config import DATA, load_config, load_secrets
from . import SourceError, get_source
from .rates import rate_at, today_rates
from .today import Today

PAGE = Path(__file__).with_name("page.html")


class Hub:
    """The poller: holds the latest snapshot. Thread-safe enough: the snapshot is replaced whole."""

    def __init__(self, cfg: dict, secrets, source=None, clock=None):
        self.cfg, self.secrets = cfg, secrets
        self.tz = cfg["site"]["timezone"]
        self.h = cfg["hub"]
        self.source = source or get_source(cfg)
        self.clock = clock or (lambda: pd.Timestamp.now(tz=self.tz))
        self.today = Today(DATA / "hub" / "today.json")
        self._rates, self._rates_key = None, None
        self._axle, self._axle_at = None, 0.0
        self.snapshot = {"ok": False, "error": "starting", "title": self.h.get("title", "Today")}
        self.last_ok = 0.0

    def rates(self, now: pd.Timestamp):
        key = (now.date(), now.hour)          # refreshed hourly (cached by day; cheap)
        if self._rates is None or self._rates_key != key:
            try:
                self._rates = today_rates(self.cfg, self.secrets, now.date())
            except Exception:  # noqa: BLE001
                if self._rates is None or not self._rates_key or self._rates_key[0] != now.date():
                    self._rates = today_rates(self.cfg, {}, now.date())
            self._rates_key = key
        return self._rates

    def axle_event(self, now: pd.Timestamp) -> dict | None:
        if (self.cfg.get("vpp") or {}).get("provider") != "axle" or not self.secrets.get("AXLE_TOKEN"):
            return None
        if time.monotonic() - self._axle_at >= 60 * float(self.h.get("axle_poll_minutes", 15)) or not self._axle_at:
            self._axle_at = time.monotonic()
            try:
                self._axle = axle.next_event(self.secrets["AXLE_TOKEN"], self.tz)
            except Exception:  # noqa: BLE001 - keep the last answer
                pass
        ev = self._axle
        if not ev or ev["end"] <= now.to_pydatetime():
            return None
        start = pd.Timestamp(ev["start"])
        when = "today" if start.date() == now.date() else ("tomorrow" if (start.date() - now.date()).days == 1 else f"{start:%a %d %b}")
        return {"direction": ev["direction"] or "?", "when": when, "start": f"{start:%H:%M}",
                "end": f"{pd.Timestamp(ev['end']):%H:%M}", "now": start <= now}

    def poll(self) -> dict:
        now = self.clock()
        base = {"title": self.h.get("title", "Today"), "time": now.strftime("%H:%M"),
                "date": now.strftime("%a %d %b")}
        try:
            r = self.source.read()
        except SourceError as e:
            old = self.snapshot if self.snapshot.get("ok") else {}
            self.snapshot = {**old, **base, "ok": False, "error": str(e),
                             "stale_min": round((time.monotonic() - self.last_ok) / 60) if self.last_ok else None}
            return self.snapshot
        rates = self.rates(now)
        rate = rate_at(rates, now)
        cost = self.today.update(r, now, rate["import_p"], rate["export_p"])
        self.last_ok = time.monotonic()
        self.snapshot = {**base, "ok": True, "error": None, "reading": r.as_dict(), "rate": rate,
                         "cost": cost, "axle": self.axle_event(now),
                         "capacity_kwh": self.cfg["battery"]["capacity_kwh"]}
        return self.snapshot

    def run(self, stop: threading.Event):
        every = max(10.0, float(self.h.get("poll_seconds", 60)))
        while not stop.is_set():
            try:
                self.poll()
            except Exception as e:  # noqa: BLE001 - never let the poller die
                self.snapshot = {**self.snapshot, "ok": False, "error": f"{type(e).__name__}: {e}"}
            stop.wait(every)


def handler_for(hub: Hub, page: bytes):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                self._send(200, page, "text/html; charset=utf-8")
            elif path == "/data.json":
                self._send(200, json.dumps(hub.snapshot, default=str).encode(), "application/json")
            elif path == "/health":
                fresh = hub.last_ok and time.monotonic() - hub.last_ok < 10 * float(hub.h.get("poll_seconds", 60))
                self._send(200 if fresh else 503, b"ok" if fresh else b"stale", "text/plain")
            else:
                self._send(404, b"not found", "text/plain")

        def log_message(self, *a):  # quiet
            pass
    return Handler


def serve() -> None:
    cfg, secrets = load_config(), load_secrets()
    hub = Hub(cfg, secrets)
    stop = threading.Event()
    threading.Thread(target=hub.run, args=(stop,), daemon=True).start()
    h = cfg["hub"]
    srv = ThreadingHTTPServer((h.get("listen", "0.0.0.0"), int(h.get("port", 8080))), handler_for(hub, PAGE.read_bytes()))
    print(f"serving the page on port {h.get('port', 8080)}")
    try:
        srv.serve_forever()
    finally:
        stop.set()
