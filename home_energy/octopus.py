"""Octopus Energy REST API: half-hourly consumption and tariff unit rates."""
from __future__ import annotations

from datetime import time

import numpy as np
import pandas as pd
import requests

from .config import CACHE, Period, parse_hhmm
from .http import cached, get_json

BASE = "https://api.octopus.energy/v1"


def _iso(ts: pd.Timestamp) -> str:
    return ts.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


class Octopus:
    def __init__(self, api_key: str, allow_fetch: bool = True):
        self.s = requests.Session()
        self.s.auth = (api_key, "")
        self.allow_fetch = allow_fetch

    def _paged(self, url: str, params: dict, label: str) -> list[dict]:
        out: list[dict] = []
        data = get_json(self.s, url, label, params)
        out += data.get("results", [])
        while data.get("next"):
            data = get_json(self.s, data["next"], label)
            out += data.get("results", [])
        return out

    # ---- consumption -------------------------------------------------
    def consumption(self, which: str, mpan: str, serial: str, period: Period) -> pd.Series:
        """kWh per half-hour, indexed by UTC slot start. which = 'import' | 'export'."""
        path = CACHE / "octopus" / f"consumption_{which}_{period.start}_{period.end}.json"
        url = f"{BASE}/electricity-meter-points/{mpan}/meters/{serial}/consumption/"
        params = {"period_from": _iso(period.start_utc), "period_to": _iso(period.end_utc),
                  "page_size": 25000, "order_by": "period"}
        rows = cached(path, lambda: self._paged(url, params, f"Octopus {which} consumption"),
                      self.allow_fetch)
        if not rows:
            return pd.Series(dtype=float, name=f"{which}_kwh")
        df = pd.DataFrame(rows)
        idx = pd.to_datetime(df["interval_start"], utc=True)
        s = pd.Series(df["consumption"].astype(float).values, index=idx, name=f"{which}_kwh")
        return s[~s.index.duplicated()].sort_index()

    # ---- tariffs -----------------------------------------------------
    def account(self, account_no: str) -> dict:
        path = CACHE / "octopus" / "account.json"
        return cached(path, lambda: get_json(self.s, f"{BASE}/accounts/{account_no}/", "Octopus account"),
                      self.allow_fetch)

    @staticmethod
    def agreements(account: dict, mpan: str) -> list[dict]:
        for prop in account.get("properties", []):
            for mp in prop.get("electricity_meter_points", []):
                if mp.get("mpan") == mpan:
                    return mp.get("agreements", [])
        return []

    @staticmethod
    def product_code(tariff_code: str) -> str:
        # E-1R-INTELLI-VAR-24-10-29-A -> INTELLI-VAR-24-10-29
        return "-".join(tariff_code.split("-")[2:-1])

    def unit_rates(self, tariff_code: str, period: Period) -> pd.DataFrame:
        product = self.product_code(tariff_code)
        path = CACHE / "octopus" / f"rates_{tariff_code}_{period.start}_{period.end}.json"
        url = f"{BASE}/products/{product}/electricity-tariffs/{tariff_code}/standard-unit-rates/"
        params = {"period_from": _iso(period.start_utc), "period_to": _iso(period.end_utc),
                  "page_size": 1500}
        rows = cached(path, lambda: self._paged(url, params, f"Octopus rates {tariff_code}"),
                      self.allow_fetch)
        df = pd.DataFrame(rows)
        if df.empty:
            return df
        if "payment_method" in df:
            df = df[df["payment_method"].isin([None, "DIRECT_DEBIT"]) | df["payment_method"].isna()]
        df["valid_from"] = pd.to_datetime(df["valid_from"], utc=True)
        df["valid_to"] = pd.to_datetime(df["valid_to"], utc=True).fillna(pd.Timestamp.max.tz_localize("UTC"))
        return df[["valid_from", "valid_to", "value_inc_vat"]].sort_values("valid_from")

    def standing_charge_by_day(self, account: dict, mpan: str, period: Period) -> pd.Series:
        """Standing charge (p/day inc VAT) for each local date in the period; NaN if unknown."""
        days = pd.Series(np.nan, index=pd.Index(period.local_dates(), name="date"))
        for ag in self.agreements(account, mpan):
            code = ag["tariff_code"]
            a_from = pd.Timestamp(ag["valid_from"]).tz_convert(period.tz).date() if ag.get("valid_from") else period.start
            a_to = pd.Timestamp(ag["valid_to"]).tz_convert(period.tz).date() if ag.get("valid_to") else None
            path = CACHE / "octopus" / f"standing_{code}_{period.start}_{period.end}.json"
            url = f"{BASE}/products/{self.product_code(code)}/electricity-tariffs/{code}/standing-charges/"
            params = {"period_from": _iso(period.start_utc), "period_to": _iso(period.end_utc), "page_size": 1500}
            rows = cached(path, lambda: self._paged(url, params, f"Octopus standing charge {code}"), self.allow_fetch)
            for r in rows:
                if r.get("payment_method") not in (None, "DIRECT_DEBIT"):
                    continue
                f = pd.Timestamp(r["valid_from"]).tz_convert(period.tz).date()
                t = pd.Timestamp(r["valid_to"]).tz_convert(period.tz).date() if r.get("valid_to") else None
                for d in days.index:
                    if d >= max(f, a_from) and (t is None or d < t) and (a_to is None or d < a_to):
                        days[d] = r["value_inc_vat"]
        return days

    def rates_for_slots(self, account: dict, mpan: str, period: Period,
                        slots: pd.DatetimeIndex) -> tuple[pd.Series, list[str]]:
        """p/kWh per slot from the API (NaN where unknown) and the tariff codes used."""
        out = pd.Series(np.nan, index=slots)
        codes = []
        far = pd.Timestamp.max.tz_localize("UTC")
        for ag in self.agreements(account, mpan):
            a_from = pd.Timestamp(ag["valid_from"]).tz_convert("UTC") if ag.get("valid_from") else slots[0]
            a_to = pd.Timestamp(ag["valid_to"]).tz_convert("UTC") if ag.get("valid_to") else far
            if a_to <= period.start_utc or a_from >= period.end_utc:
                continue
            code = ag["tariff_code"]
            codes.append(code)
            rates = self.unit_rates(code, period)
            in_ag = (slots >= a_from) & (slots < a_to)
            for r in rates.itertuples():
                m = in_ag & (slots >= r.valid_from) & (slots < r.valid_to)
                out[m] = r.value_inc_vat
        return out, codes


# ---- local-time tariff windows ----------------------------------------
def _in_window(t: pd.Series, start: time, end: time) -> np.ndarray:
    mins = t.dt.hour * 60 + t.dt.minute
    a, b = start.hour * 60 + start.minute, end.hour * 60 + end.minute
    return ((mins >= a) | (mins < b)).values if a > b else ((mins >= a) & (mins < b)).values


def tariff_frame(slots: pd.DatetimeIndex, cfg: dict) -> pd.DataFrame:
    """Off-peak tag and fallback import/export rates per slot, windows in local time."""
    t = cfg["tariff"]
    fb = t["fallback"]
    local = pd.Series(slots.tz_convert(cfg["site"]["timezone"]), index=slots)
    offpeak = _in_window(local, parse_hhmm(t["offpeak_start"]), parse_hhmm(t["offpeak_end"]))
    night = _in_window(local, parse_hhmm(fb["flux_night_start"]), parse_hhmm(fb["flux_night_end"]))
    peak = _in_window(local, parse_hhmm(fb["flux_peak_start"]), parse_hhmm(fb["flux_peak_end"]))
    exp = np.where(night, fb["export_night"], np.where(peak, fb["export_peak"], fb["export_day"]))
    return pd.DataFrame({
        "local_time": local,  # keep the time zone: .values would silently turn this into UTC
        "is_offpeak": offpeak,
        "fallback_import_p": np.where(offpeak, fb["import_offpeak"], fb["import_peak"]),
        "fallback_export_p": exp,
    }, index=slots)
