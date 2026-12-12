"""Turbine power curve, valuation cases and clock changes."""
import unittest
from datetime import date

import numpy as np
import pandas as pd

from home_energy import model
from home_energy.config import Period

CFG = {"grid": {"export_limit_kw": 1.0},
       "battery": {"capacity_kwh": 13.5, "soc_full_pct": 95, "round_trip_eff": 0.9}}


def frame(idx, **cols):
    df = pd.DataFrame(cols, index=idx)
    df["local_time"] = idx.tz_convert("Europe/London")
    return df


class ClockChanges(unittest.TestCase):
    def test_half_hours_per_day(self):
        for d, n in ((date(2026, 3, 29), 46), (date(2026, 10, 25), 50), (date(2025, 11, 1), 48)):
            self.assertEqual(len(Period(d, d, "Europe/London").slots()), n, d)


class PowerCurve(unittest.TestCase):
    def test_cut_in_rated_cut_out(self):
        t = {"air_density": 1.225, "rotor_area_m2": 3.8, "cp": 0.3, "rated_w": 1000, "cut_in_ms": 3, "cut_out_ms": 25}
        p = model.power_w(pd.Series([2.9, 3.0, 10.0, 15.0, 25.0]), t)
        self.assertEqual(p[0], 0)
        self.assertAlmostEqual(p[2], 0.5 * 1.225 * 3.8 * 0.3 * 1000, places=3)
        self.assertEqual(p[3], 1000)
        self.assertEqual(p[4], 0)


class Valuation(unittest.TestCase):
    def setUp(self):
        self.idx = pd.date_range("2025-11-01", periods=5, freq="30min", tz="UTC")
        self.df = frame(self.idx, import_kwh=[0.3, 0, 0, 0, 0], export_kwh=[0, 0, 0.4, 0, 0.1],
                        import_rate_p=25.0, export_rate_p=15.0, peak_import_rate_p=25.0,
                        cheap_import_rate_p=7.0, soc_pct=[50, 50, 50, 99, np.nan], is_offpeak=False)
        self.net = pd.Series([0.5, 0.2, 0.3, 0.2, -0.005], index=self.idx)

    def test_displacement_export_curtailment_standby(self):
        v = model.value(self.df, self.net, CFG)
        self.assertAlmostEqual(v.displaced_peak_kwh.iloc[0], 0.3)
        self.assertAlmostEqual(v.exported_kwh.iloc[0], 0.2)
        self.assertAlmostEqual(v.exported_kwh.iloc[2], 0.1)        # export limit headroom
        self.assertAlmostEqual(v.curtailed_kwh.iloc[2], 0.2)
        self.assertEqual(v.ub_stored_kwh.iloc[3], 0)               # battery full
        self.assertAlmostEqual(v.standby_cost_p.iloc[4], 0.005 * 15)

    def test_battery_headroom(self):
        df = self.df.copy(); df["soc_pct"] = 94.0
        self.assertAlmostEqual(model.value(df, self.net, CFG).ub_stored_kwh.iloc[2], 0.135)

    def test_realistic_case_between_base_and_upper(self):
        idx = pd.date_range("2025-11-01 17:00", periods=4, freq="30min", tz="UTC")
        df = frame(idx, import_kwh=[0, 1.0, 0, 0], export_kwh=0.0, import_rate_p=25.0, export_rate_p=15.0,
                   peak_import_rate_p=25.0, cheap_import_rate_p=7.0, soc_pct=50.0, is_offpeak=False)
        v = model.value(df, pd.Series([0.2, 0, 0.1, 0], index=idx), CFG)
        self.assertAlmostEqual(v.real_stored_to_peak_kwh.sum(), 0.18)
        self.assertAlmostEqual(v.real_stored_to_cheap_kwh.sum(), 0.09)
        self.assertLessEqual(v.value_base_p.sum(), v.value_real_p.sum())
        self.assertLessEqual(v.value_real_p.sum(), v.value_upper_p.sum())

    def test_forced_export_above_floor(self):
        idx = pd.to_datetime(["2025-11-01 12:00", "2025-11-01 17:00", "2025-11-01 17:30", "2025-11-01 20:00"]).tz_localize("UTC")
        df = frame(idx, import_kwh=[0, 0, 0, 1.0], export_kwh=0.0, import_rate_p=30.0,
                   export_rate_p=[10.0, 29.5, 29.5, 10.0], peak_import_rate_p=30.0,
                   cheap_import_rate_p=7.0, soc_pct=[60, 39, 39, 20], is_offpeak=False)
        cfg = {"grid": {"export_limit_kw": 0}, "battery": {**CFG["battery"], "forced_export_start": "16:30",
               "forced_export_end": "19:00", "forced_export_floor_pct": 40, "forced_export_max_kw": 4.5}}
        v = model.value(df, pd.Series([0.5, 0, 0, 0], index=idx), cfg)
        self.assertAlmostEqual(v.real_stored_to_export_kwh.sum(), 0.45 - 0.135)
        self.assertAlmostEqual(v.real_stored_to_peak_kwh.sum(), 0.135)


if __name__ == "__main__":
    unittest.main()
