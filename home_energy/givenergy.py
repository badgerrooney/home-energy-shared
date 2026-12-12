"""GivEnergy Cloud API: inverter data points, cached raw per serial per day."""
from __future__ import annotations

import json
import time
from datetime import date

import pandas as pd
import requests

from .config import CACHE
from .http import FetchError, cached, get_json

BASE = "https://api.givenergy.cloud/v1"

# column -> path inside each data point
FIELDS = {
    "solar_w": ("power", "solar", "power"),
    "grid_w": ("power", "grid", "power"),
    "battery_w": ("power", "battery", "power"),
    "soc_pct": ("power", "battery", "percent"),
    "consumption_w": ("power", "consumption", "power"),
}


def _dig(d, path):
    for k in path:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


class BudgetExhausted(FetchError):
    pass


class PagingError(FetchError):
    pass


class GivEnergy:
    """Rate-limit-conscious client: paced calls, a hard per-run call budget, no retry on 429.

    Every completed day is cached, so a run that stops early resumes on the next run.
    """

    LEDGER = CACHE / "givenergy" / "_calls.json"
    MAX_PAGES_PER_DAY = 3

    def __init__(self, token: str, allow_fetch: bool = True, daily_limit: int = 48,
                 reserve: int = 8, min_interval_s: float = 6.0, page_size: int = 1000):
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/json"})
        self.allow_fetch = allow_fetch
        self.daily_limit = daily_limit
        self.reserve = reserve
        self.min_interval_s = min_interval_s
        self.page_size = page_size
        self.calls = 0
        self._last = 0.0
        self.pages_last_day = 0

    @classmethod
    def from_config(cls, token: str, g: dict, allow_fetch: bool = True) -> "GivEnergy":
        return cls(token, allow_fetch, g["daily_call_limit"], g["reserve_calls"],
                   g["min_interval_s"], g["page_size"])

    # ---- call ledger: GivEnergy's allowance resets at midnight UK time ----
    def _ledger(self) -> list[float]:
        try:
            stamps = json.loads(self.LEDGER.read_text())
        except (FileNotFoundError, ValueError):
            stamps = []
        midnight = pd.Timestamp.now(tz="Europe/London").normalize().timestamp()
        return [t for t in stamps if t >= midnight]

    def used_24h(self) -> int:
        return len(self._ledger())

    def remaining(self) -> int:
        return max(0, self.daily_limit - self.reserve - self.used_24h())

    def _record_call(self) -> None:
        stamps = self._ledger() + [time.time()]
        self.LEDGER.parent.mkdir(parents=True, exist_ok=True)
        self.LEDGER.write_text(json.dumps(stamps))

    @staticmethod
    def path(serial: str, day: date):
        return CACHE / "givenergy" / serial / f"{day.isoformat()}.json"

    def is_cached(self, serial: str, day: date) -> bool:
        return self.path(serial, day).exists()

    def _get(self, url: str, label: str, params: dict | None, json_body: dict | None = None) -> dict:
        if self.remaining() <= 0:
            raise BudgetExhausted(
                f"GivEnergy budget used ({self.used_24h()} calls today, limit "
                f"{self.daily_limit} minus {self.reserve} reserve) — rerun later to continue")
        wait = self.min_interval_s - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self.calls += 1
        self._record_call()  # count it even if it fails: the server probably did
        try:
            return get_json(self.s, url, label, params, retries=0, retry_429=False, json_body=json_body)
        finally:
            self._last = time.monotonic()

    def day_raw(self, serial: str, day: date, label: str) -> list[dict]:
        def fetch():
            points, page = [], 1
            while True:
                j = self._get(f"{BASE}/inverter/{serial}/data-points/{day.isoformat()}",
                              f"GivEnergy {label} {day}", {"page": page, "pageSize": self.page_size})
                points += j.get("data", [])
                if not (j.get("links") or {}).get("next"):
                    self.pages_last_day = page
                    return points
                if page >= self.MAX_PAGES_PER_DAY:
                    raise PagingError(
                        f"GivEnergy {label} {day}: more than {self.MAX_PAGES_PER_DAY} pages for one day "
                        f"({len(points)} points so far) — page_size is probably being ignored; stopped")
                page += 1

        return cached(self.path(serial, day), fetch, self.allow_fetch)


    # ---- energy flows: half-hourly kWh by flow ------------------------------------
    # The API returns at most 1000 half-hours per request (~20 days) and end_time is
    # exclusive, so each month is fetched in two halves: 1st-15th and 16th-end.
    @staticmethod
    def flows_path(serial: str, key: str):
        return CACHE / "givenergy" / "flows" / serial / f"{key}.json"

    def flows_cached(self, serial: str, key: str) -> bool:
        return self.flows_path(serial, key).exists()

    def flows_chunk(self, serial: str, first: date, end_excl: date, key: str, label: str,
                    refresh: bool = False) -> list:
        """POST energy-flows for [first, end_excl), half-hourly, all 7 types."""
        def fetch():
            j = self._get(f"{BASE}/inverter/{serial}/energy-flows", f"GivEnergy {label} flows {key}", None,
                          {"start_time": first.isoformat(), "end_time": end_excl.isoformat(),
                           "grouping": 0, "types": [0, 1, 2, 3, 4, 5, 6]})
            data = j.get("data", [])
            recs = list(data.values()) if isinstance(data, dict) else data
            expected = (end_excl - first).days * 48
            if len(recs) < 0.85 * expected:  # don't cache a short chunk; small gaps are filled later
                raise FetchError(f"GivEnergy {label} flows {key}: only {len(recs)} of ~{expected} "
                                 "half-hours returned; not cached")
            return recs

        return cached(self.flows_path(serial, key), fetch, self.allow_fetch, refresh=refresh)


FLOW_NAMES = {"0": "pv_home", "1": "pv_batt", "2": "pv_grid", "3": "grid_home",
              "4": "grid_batt", "5": "batt_home", "6": "batt_grid"}


def parse_flows(records: list, tz: str = "Europe/London") -> pd.DataFrame:
    """Records -> kWh per half-hour by flow, indexed by UTC slot start.
    start_time is the inverter's local time ("YYYY-MM-DD HH:MM"), not ISO 8601."""
    if not records:
        return pd.DataFrame(columns=list(FLOW_NAMES.values()), index=pd.DatetimeIndex([], tz="UTC"), dtype=float)
    rows = []
    for r in records:
        d = r.get("data") or {}
        rows.append({"t": r.get("start_time"), **{v: float(d.get(k, 0) or 0) for k, v in FLOW_NAMES.items()}})
    df = pd.DataFrame(rows)
    naive = pd.to_datetime(df["t"])
    try:  # the clocks-back hour repeats: infer which is which from order
        local = naive.dt.tz_localize(tz, ambiguous="infer", nonexistent="shift_forward")
    except Exception:
        local = naive.dt.tz_localize(tz, ambiguous="NaT", nonexistent="shift_forward")
    df.index = local.dt.tz_convert("UTC")
    df = df[df.index.notna()].drop(columns="t")
    return df.groupby(level=0).sum().sort_index()


def parse_points(points: list[dict]) -> pd.DataFrame:
    if not points:
        return pd.DataFrame(columns=list(FIELDS), index=pd.DatetimeIndex([], tz="UTC"), dtype=float)
    rows = {col: [_dig(p, path) for p in points] for col, path in FIELDS.items()}
    idx = pd.to_datetime([p.get("time") for p in points], utc=True)
    df = pd.DataFrame(rows, index=idx).apply(pd.to_numeric, errors="coerce")
    return df[~df.index.duplicated()].sort_index()


def to_half_hours(df: pd.DataFrame) -> pd.DataFrame:
    """Mean power (W) and SOC over each half-hour, labelled by slot start."""
    out = df.resample("30min", label="left", closed="left").mean()
    out["n_points"] = df["solar_w"].resample("30min", label="left", closed="left").count()
    return out
