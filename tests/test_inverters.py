"""Brand-neutral inverter layer: CSV plug-in and deriving detailed flows from totals."""
import shutil
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from home_energy import inverters
from home_energy.config import Period, load_config
from home_energy.inverters import csv_import

CFG = load_config(Path(__file__).resolve().parent.parent / "config.default.toml")


class DeriveFlows(unittest.TestCase):
    def test_split_from_totals_and_meter(self):
        idx = pd.date_range("2026-06-01 12:00", periods=1, freq="30min", tz="UTC")
        fl = pd.DataFrame({"solar_kwh": [1.0], "batt_charge_kwh": [0.5], "batt_discharge_kwh": [0.0],
                           **{k: [float("nan")] for k in inverters.FLOWS}}, index=idx)
        out = inverters.derive_flows(fl, pd.Series([0.2], index=idx), pd.Series([0.3], index=idx)).iloc[0]
        self.assertAlmostEqual(out.pv_batt, 0.5)
        self.assertAlmostEqual(out.pv_grid, 0.3)
        self.assertAlmostEqual(out.pv_home, 0.2)
        self.assertAlmostEqual(out.grid_home, 0.2)
        self.assertAlmostEqual(out.batt_grid, 0.0)

    def test_evening_battery_export(self):
        idx = pd.date_range("2026-12-01 17:00", periods=1, freq="30min", tz="UTC")
        fl = pd.DataFrame({"solar_kwh": [0.0], "batt_charge_kwh": [0.0], "batt_discharge_kwh": [2.0],
                           **{k: [float("nan")] for k in inverters.FLOWS}}, index=idx)
        out = inverters.derive_flows(fl, pd.Series([0.0], index=idx), pd.Series([1.5], index=idx)).iloc[0]
        self.assertAlmostEqual(out.batt_grid, 1.5)
        self.assertAlmostEqual(out.batt_home, 0.5)

    def test_brands_with_detailed_flows_are_untouched(self):
        idx = pd.date_range("2026-06-01", periods=1, freq="30min", tz="UTC")
        fl = pd.DataFrame({"solar_kwh": [1.0], "batt_charge_kwh": [0.0], "batt_discharge_kwh": [0.0],
                           **{k: [0.1] for k in inverters.FLOWS}}, index=idx)
        out = inverters.derive_flows(fl, pd.Series([9.0], index=idx), pd.Series([9.0], index=idx))
        self.assertTrue((out[inverters.FLOWS] == 0.1).all(axis=None))


class CsvPlugin(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._data = csv_import.DATA
        csv_import.DATA = self.tmp
        (self.tmp / "inverter").mkdir()
        (self.tmp / "inverter" / "export.csv").write_text(
            "time,solar_kwh,battery_charge_kwh,battery_discharge_kwh,soc_pct\n"
            "2026-07-01 12:00,0.4,0.2,0,50\n2026-07-01 12:15,0.5,0.3,0,52\n"   # two 15-minute rows -> one half-hour
            "2026-07-01 12:30,0.6,0.1,0,55\n")

    def tearDown(self):
        csv_import.DATA = self._data
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_half_hourly_totals_and_soc(self):
        from datetime import date
        slots = Period(date(2026, 7, 1), date(2026, 7, 1), "Europe/London").slots()
        inv = inverters.get({**CFG, "inverter": {"provider": "csv"}}, {}, allow_fetch=False)
        fl, me = inv.flows(slots), inv.measured(slots)
        t = pd.Timestamp("2026-07-01 11:00", tz="UTC")   # 12:00 BST
        self.assertAlmostEqual(fl.loc[t, "solar_kwh"], 0.9)
        self.assertAlmostEqual(fl.loc[t, "batt_charge_kwh"], 0.5)
        self.assertEqual(me.loc[t, "soc_pct"], 50)
        self.assertTrue(fl["solar_kwh"].isna().sum() > 40)   # hours with no data stay unknown
        self.assertIsNone(inv.forced_export())               # CSV can't control a battery

    def test_unknown_provider(self):
        with self.assertRaises(SystemExit):
            inverters.get({**CFG, "inverter": {"provider": "acme"}}, {})


if __name__ == "__main__":
    unittest.main()
