"""GivEnergy energy-flows fetching against a mock API: call counts, caching and stop rules.
GivEnergy allows 48 calls a day, so every stop rule here protects the real allowance."""
import json
import shutil
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path

import pandas as pd

import home_energy.gedata as gd
import home_energy.givenergy as gv
import home_energy.http as hh
from home_energy.config import Period, load_config

CFG = load_config(Path(__file__).resolve().parent.parent / "config.default.toml")
CFG["givenergy"]["min_interval_s"] = 0
PERIODS = [Period(date(2025, 11, 1), date(2026, 2, 28), "Europe/London"),
           Period(date(2025, 12, 1), date(2026, 11, 30), "Europe/London")]


class Secrets(dict):
    serials = ["INV1", "INV2"]


class R:
    def __init__(self, code, body=None):
        self.status_code, self._b, self.headers = code, body or {}, {}

    def json(self):
        return self._b


class FlowsFetch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._cache, self._ledger, self._post = gv.CACHE, gv.GivEnergy.LEDGER, hh.requests.Session.post
        gv.CACHE = self.tmp
        gv.GivEnergy.LEDGER = self.tmp / "calls.json"
        self.calls = 0

    def tearDown(self):
        gv.CACHE, gv.GivEnergy.LEDGER, hh.requests.Session.post = self._cache, self._ledger, self._post
        shutil.rmtree(self.tmp, ignore_errors=True)

    def serve(self, mode):
        def post(_self, url, params=None, json=None, timeout=None):
            self.calls += 1
            assert url.endswith("/energy-flows") and json["grouping"] == 0
            if mode in (401, 429):
                return R(mode)
            times = pd.date_range(json["start_time"], json["end_time"], freq="30min", inclusive="left")
            if len(times) > 1000:  # the real API's undocumented cap
                return R(422, {"message": "maximum allowed is 1000"})
            if mode == "short":
                times = times[:100]
            return R(200, {"data": [{"start_time": t.strftime("%Y-%m-%d %H:%M"), "data": {"0": 0.1}} for t in times]})
        hh.requests.Session.post = post

    def fetch(self):
        return gd.fetch(CFG, Secrets(GIVENERGY_TOKEN="t"), PERIODS, set(), True)

    def cached(self):
        d = self.tmp / "givenergy" / "flows" / "INV1"
        return len(list(d.glob("*.json"))) if d.exists() else 0

    def test_full_year_in_half_months(self):
        self.serve("ok")
        self.assertEqual(self.fetch()["todo"], 0)
        self.assertEqual((self.calls, self.cached()), (26, 26))
        self.serve("ok"); self.calls = 0
        self.fetch()
        self.assertEqual(self.calls, 0)  # everything cached: no calls

    def test_bad_token_stops_after_one_call(self):
        self.serve(401); self.fetch()
        self.assertEqual((self.calls, self.cached()), (1, 0))

    def test_rate_limit_stops_after_one_call(self):
        self.serve(429); self.fetch()
        self.assertEqual(self.calls, 1)

    def test_short_answers_not_cached_and_stop_after_two(self):
        self.serve("short"); self.fetch()
        self.assertEqual((self.calls, self.cached()), (2, 0))

    def test_daily_allowance(self):
        gv.GivEnergy.LEDGER.parent.mkdir(parents=True, exist_ok=True)
        gv.GivEnergy.LEDGER.write_text(json.dumps([time.time()] * 41))  # 5 left of 48 minus 2 reserve
        self.serve("ok"); self.fetch()
        self.assertEqual(self.calls, 5)


if __name__ == "__main__":
    unittest.main()
