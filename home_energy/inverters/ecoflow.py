"""EcoFlow plug-in (EcoFlow IoT Developer Platform "Open API").

EcoFlow's API gives *current* readings only (no half-hourly history), so a small logger records
them every few minutes and the analysis builds half-hours from those logs. History therefore
starts when the logger starts; older months can come from the CSV plug-in if you have exports.

.env:   ECOFLOW_ACCESS_KEY, ECOFLOW_SECRET_KEY  (developer portal: developer-eu.ecoflow.com for
        UK/EU accounts, developer.ecoflow.com for US), ECOFLOW_SERIALS (the main unit's serial)
config: [ecoflow] region ("eu"/"us"), product ("powerocean" or "stream"), poll_minutes,
        and the sign conventions below if your unit reports the opposite direction.

Commands:
  python -m home_energy.inverters.ecoflow devices   # list your units (check the serial)
  python -m home_energy.inverters.ecoflow probe     # one reading, all values (check keys/signs)
  python -m home_energy.inverters.ecoflow log       # record one reading (run every poll_minutes)

Control: PowerOcean has no settings in the Open API, so the Axle guard can't switch it; STREAM's
documented settings don't include a forced-export switch either.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import random
import sys
import time
from datetime import date, timedelta

import numpy as np
import pandas as pd
import requests

from ..config import DATA
from ..http import AuthError, FetchError
from . import FLOWS, Inverter

HOSTS = {"eu": "https://api-e.ecoflow.com", "us": "https://api-a.ecoflow.com"}

# Values per product: battery level, and powers in W.
PRODUCTS = {
    "powerocean": {"soc": "bpSoc", "solar_w": "mpptPwr", "grid_w": "sysGridPwr", "battery_w": "bpPwr", "load_w": "sysLoadPwr"},
    "stream":     {"soc": "cmsBattSoc", "solar_w": "powGetPvSum", "grid_w": "gridConnectionPower",
                   "battery_w": "powGetBpCms", "load_w": "powGetSysLoad"},
}
# What a positive reading means. STREAM: documented. PowerOcean: not documented, so check with
# `probe` and override in config ([ecoflow] grid_positive = "import"/"export",
# battery_positive = "charge"/"discharge").
SIGNS = {"powerocean": {"grid_positive": "import", "battery_positive": "discharge"},
         "stream": {"grid_positive": "import", "battery_positive": "charge"}}


# ---- request signing (official algorithm; tested against EcoFlow's example) ----------------
def _flatten(obj, prefix="") -> list[tuple[str, str]]:
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out += _flatten(v, f"{prefix}.{k}" if prefix else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out += _flatten(v, f"{prefix}[{i}]")
    else:
        out.append((prefix, str(obj).lower() if isinstance(obj, bool) else str(obj)))
    return out


def sign_string(params: dict, access_key: str, nonce: str, timestamp: str) -> str:
    pairs = sorted(_flatten(params or {}))
    head = "&".join(f"{k}={v}" for k, v in pairs)
    tail = f"accessKey={access_key}&nonce={nonce}&timestamp={timestamp}"
    return f"{head}&{tail}" if head else tail


def sign(params: dict, access_key: str, secret_key: str, nonce: str, timestamp: str) -> str:
    msg = sign_string(params, access_key, nonce, timestamp)
    return hmac.new(secret_key.encode(), msg.encode(), hashlib.sha256).hexdigest()


class Client:
    def __init__(self, access_key: str, secret_key: str, region: str = "eu"):
        if region not in HOSTS:
            raise SystemExit(f'[ecoflow] region must be one of {", ".join(HOSTS)}')
        self.ak, self.sk, self.host = access_key, secret_key, HOSTS[region]
        self.s = requests.Session()

    def _get(self, path: str, params: dict | None = None):
        nonce, ts = str(random.randint(100000, 999999)), str(int(time.time() * 1000))
        headers = {"accessKey": self.ak, "nonce": nonce, "timestamp": ts,
                   "sign": sign(params or {}, self.ak, self.sk, nonce, ts)}
        try:
            r = self.s.get(self.host + path, params=params, headers=headers, timeout=30)
        except requests.RequestException as e:
            raise FetchError(f"EcoFlow: network error ({type(e).__name__})") from None
        if r.status_code in (401, 403):
            raise AuthError(f"EcoFlow: HTTP {r.status_code}, keys rejected")
        if r.status_code >= 400:
            raise FetchError(f"EcoFlow: HTTP {r.status_code}")
        j = r.json()
        if str(j.get("code")) != "0":
            raise FetchError(f"EcoFlow: {j.get('message') or 'error'} (code {j.get('code')})")
        return j.get("data")

    def devices(self) -> list:
        return self._get("/iot-open/sign/device/list") or []

    def quota_all(self, sn: str) -> dict:
        return self._get("/iot-open/sign/device/quota/all", {"sn": sn}) or {}


def _pick(data: dict, key: str):
    """A value by key, also matching prefixed keys some units use (e.g. '96_8.bpSoc')."""
    if key in data:
        return data[key]
    for k, v in data.items():
        if k.endswith("." + key):
            return v
    return None


class EcoFlowInverter(Inverter):
    name = "ecoflow"

    def __init__(self, cfg, secrets, allow_fetch=True):
        super().__init__(cfg, secrets, allow_fetch)
        e = cfg.get("ecoflow") or {}
        self.product = e.get("product", "powerocean")
        if self.product not in PRODUCTS:
            raise SystemExit(f'[ecoflow] product must be one of {", ".join(PRODUCTS)}')
        self.keys = PRODUCTS[self.product]
        self.signs = {**SIGNS[self.product], **{k: e[k] for k in ("grid_positive", "battery_positive") if k in e}}

    @property
    def folder(self):
        return DATA / "ecoflow"

    # ---- logging -------------------------------------------------------------------------
    def client(self) -> Client:
        self.secrets.require("ECOFLOW_ACCESS_KEY", "ECOFLOW_SECRET_KEY")
        return Client(self.secrets["ECOFLOW_ACCESS_KEY"], self.secrets["ECOFLOW_SECRET_KEY"],
                      (self.cfg.get("ecoflow") or {}).get("region", "eu"))

    def serial(self) -> str:
        sns = [s.strip() for s in self.secrets.get("ECOFLOW_SERIALS", "").split(",") if s.strip()]
        if not sns:
            raise SystemExit("Set ECOFLOW_SERIALS in .env (run: python -m home_energy.inverters.ecoflow devices)")
        return sns[0]

    def reading(self) -> dict:
        data = self.client().quota_all(self.serial())
        row = {"time": pd.Timestamp.now(tz="UTC").isoformat()}
        for name, key in self.keys.items():
            v = _pick(data, key)
            row[name] = float(v) if v not in (None, "") else None
        return row

    def log_once(self) -> dict:
        row = self.reading()
        self.folder.mkdir(parents=True, exist_ok=True)
        f = self.folder / f"{row['time'][:10]}.csv"
        new = not f.exists()
        with open(f, "a") as fh:
            if new:
                fh.write("time,soc,solar_w,grid_w,battery_w,load_w\n")
            fh.write(",".join("" if row.get(k) is None else str(row[k])
                              for k in ("time", "soc", "solar_w", "grid_w", "battery_w", "load_w")) + "\n")
        return row

    def _logs(self, start: date, end: date) -> pd.DataFrame:
        frames, d = [], start
        while d <= end:
            f = self.folder / f"{d.isoformat()}.csv"
            if f.exists():
                frames.append(pd.read_csv(f))
            d += timedelta(days=1)
        if not frames:
            return pd.DataFrame(columns=["soc", "solar_w", "grid_w", "battery_w", "load_w"], dtype=float,
                                index=pd.DatetimeIndex([], tz="UTC"))
        df = pd.concat(frames, ignore_index=True)
        df.index = pd.to_datetime(df["time"], utc=True)
        return df.drop(columns="time").apply(pd.to_numeric, errors="coerce").sort_index()

    # ---- the plug-in interface -----------------------------------------------------------
    def _half_hours(self, slots: pd.DatetimeIndex) -> pd.DataFrame:
        df = self._logs((slots[0] - pd.Timedelta(days=1)).date(), (slots[-1] + pd.Timedelta(days=1)).date())
        hh = df.resample("30min").mean() if len(df) else pd.DataFrame(columns=df.columns, dtype=float)
        hh["n"] = df["soc"].resample("30min").count() if len(df) else np.nan
        hh["soc_first"] = df["soc"].resample("30min").first() if len(df) else np.nan
        return hh.reindex(slots)

    def flows(self, slots: pd.DatetimeIndex) -> pd.DataFrame:
        hh = self._half_hours(slots)
        ok = hh["n"] >= 2                         # at least two readings in the half-hour
        b = hh["battery_w"] if self.signs["battery_positive"] == "charge" else -hh["battery_w"]
        out = pd.DataFrame(index=slots)
        out["solar_kwh"] = (hh["solar_w"].clip(lower=0) * 0.5 / 1000).where(ok)
        out["batt_charge_kwh"] = (b.clip(lower=0) * 0.5 / 1000).where(ok)
        out["batt_discharge_kwh"] = ((-b).clip(lower=0) * 0.5 / 1000).where(ok)
        for f in FLOWS:
            out[f] = np.nan                       # worked out from totals + meter
        return out

    def measured(self, slots: pd.DatetimeIndex) -> pd.DataFrame:
        return pd.DataFrame({"soc_pct": self._half_hours(slots)["soc_first"]}, index=slots)

    def day_soc(self, day) -> list:
        df = self._logs(day, day)
        lt = df.index.tz_convert(self.cfg["site"]["timezone"]).strftime("%H:%M")
        return [(t, float(v)) for t, v in zip(lt, df["soc"]) if pd.notna(v)]


def main(argv=None) -> int:
    from ..config import load_config, load_secrets
    cmd = (argv or sys.argv[1:] or ["log"])[0]
    inv = EcoFlowInverter(load_config(), load_secrets())
    if cmd == "devices":
        for d in inv.client().devices():
            print(f"{d.get('sn')}  {d.get('deviceName', '')}  {'online' if d.get('online') else 'offline'}")
    elif cmd == "probe":
        data = inv.client().quota_all(inv.serial())
        for k in sorted(data):
            print(f"{k} = {data[k]}")
        print("\nmapped:", json.dumps(inv.reading(), indent=1))
    elif cmd == "log":
        try:
            inv.log_once()
        except FetchError as e:
            print(e)
            return 1
    else:
        print("usage: python -m home_energy.inverters.ecoflow devices|probe|log")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
