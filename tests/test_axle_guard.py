"""Axle event guard against a mock Axle API and a mock inverter, with simulated clock times."""
import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import home_energy.givenergy as gv
import home_energy.http as hh
from home_energy.config import load_config

ROOT = Path(__file__).resolve().parent.parent
EVENT = {"start_time": "2026-12-14T19:00:00+00:00", "end_time": "2026-12-14T20:00:00+00:00",
         "import_export": "export", "updated_at": "x"}


class Secrets(dict):
    serials = ["INV1", "INV2"]


class R:
    def __init__(self, code, body):
        self.status_code, self._b, self.headers = code, body, {}
        self.content = json.dumps(body).encode() if body else b""

    def json(self):
        return self._b

    def raise_for_status(self):
        if self.status_code >= 400:
            raise Exception(self.status_code)


class AxleGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        spec = importlib.util.spec_from_file_location("axle_guard", ROOT / "scripts" / "axle_guard.py")
        self.ag = ag = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ag)
        ag.STATE, ag.LOG, ag.OFF = self.tmp / "state.json", self.tmp / "guard.log", self.tmp / "off"
        self._cache, self._ledger, self._post = gv.CACHE, gv.GivEnergy.LEDGER, hh.requests.Session.post
        gv.CACHE, gv.GivEnergy.LEDGER = self.tmp, self.tmp / "calls.json"
        self.cfg = load_config(ROOT / "config.default.toml")
        self.cfg["vpp"] = {"provider": "axle"}
        self.cfg["givenergy"]["min_interval_s"] = 0
        ag.load_config = lambda *a, **k: self.cfg
        ag.load_secrets = lambda: Secrets(GIVENERGY_TOKEN="g", AXLE_TOKEN="a")
        self.inv = {"value": True, "writes": [], "fail": False}
        self.axle = {"status": 200, "body": EVENT}
        ag.requests.get = lambda *a, **k: R(self.axle["status"], self.axle["body"])

        def post(_s, url, params=None, json=None, timeout=None):
            assert "/inverter/INV1/settings/56/" in url, url  # only ever this one setting
            if url.endswith("/read"):
                return R(200, {"data": {"value": self.inv["value"]}})
            if self.inv["fail"]:
                return R(500, {})
            self.inv["writes"].append(json["value"]); self.inv["value"] = json["value"]
            return R(200, {"data": {"value": json["value"], "success": True}})
        hh.requests.Session.post = post

    def tearDown(self):
        gv.CACHE, gv.GivEnergy.LEDGER, hh.requests.Session.post = self._cache, self._ledger, self._post
        os.environ.pop("AXLE_GUARD_NOW", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def at(self, t, dry=False):
        self.cfg["axle_guard"]["dry_run"] = dry
        os.environ["AXLE_GUARD_NOW"] = t
        return self.ag.main()

    def test_pause_then_restore(self):
        self.at("2026-12-13T18:00:00+00:00"); self.assertEqual(self.inv["writes"], [])     # announced: no action
        self.at("2026-12-14T09:00:00+00:00"); self.assertEqual(self.inv["writes"], [False])
        self.at("2026-12-14T09:30:00+00:00"); self.assertEqual(self.inv["writes"], [False])
        self.at("2026-12-14T19:30:00+00:00"); self.assertEqual(self.inv["writes"], [False])
        self.at("2026-12-14T20:10:00+00:00"); self.assertEqual(self.inv["writes"], [False, True])

    def test_dry_run_never_writes(self):
        for t in ("2026-12-14T09:00:00+00:00", "2026-12-14T20:10:00+00:00"):
            self.at(t, dry=True)
        self.assertEqual(self.inv["writes"], [])

    def test_already_off_is_left_alone(self):
        self.inv["value"] = False
        for t in ("2026-12-14T09:00:00+00:00", "2026-12-14T20:10:00+00:00"):
            self.at(t)
        self.assertEqual(self.inv["writes"], [])

    def test_morning_and_import_events_ignored(self):
        self.axle["body"] = {**EVENT, "start_time": "2026-12-14T07:00:00+00:00", "end_time": "2026-12-14T08:00:00+00:00"}
        self.at("2026-12-14T06:00:00+00:00")
        self.axle["body"] = {**EVENT, "import_export": "import"}
        self.at("2026-12-14T09:00:00+00:00")
        self.assertEqual(self.inv["writes"], [])

    def test_failed_restore_is_retried(self):
        self.at("2026-12-14T09:00:00+00:00")
        self.inv["fail"] = True
        self.assertEqual(self.at("2026-12-14T20:10:00+00:00"), 1)
        self.inv["fail"] = False
        self.at("2026-12-14T20:40:00+00:00")
        self.assertIs(self.inv["value"], True)

    def test_cancelled_event_still_restored(self):
        self.at("2026-12-14T09:00:00+00:00")
        self.axle["body"] = {}
        self.at("2026-12-14T20:10:00+00:00")
        self.assertIs(self.inv["value"], True)

    def test_rejected_token_and_off_switch(self):
        self.axle["status"] = 401
        self.assertEqual(self.at("2026-12-14T09:00:00+00:00"), 1)
        self.axle["status"] = 200
        self.ag.OFF.touch()
        self.at("2026-12-14T09:00:00+00:00")
        self.assertEqual(self.inv["writes"], [])

    def test_daily_call_cap(self):
        self.cfg["axle_guard"]["max_calls_per_day"] = 1
        self.assertEqual(self.at("2026-12-14T09:00:00+00:00"), 1)
        self.assertEqual(self.inv["writes"], [])


if __name__ == "__main__":
    unittest.main()
