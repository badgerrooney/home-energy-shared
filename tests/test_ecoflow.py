"""EcoFlow plug-in: official signing example, and half-hours built from logged readings."""
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from home_energy.config import Period, load_config
from home_energy.inverters import ecoflow

CFG = load_config(Path(__file__).resolve().parent.parent / "config.default.toml")


class Signing(unittest.TestCase):
    def test_official_example(self):
        # From EcoFlow's developer documentation (generalInfo, "signature" example)
        params = {"sn": "123456789", "params": {"cmdSet": 11, "id": 24, "eps": 0}}
        s = ecoflow.sign_string(params, "Fp4SvIprYSDPXtYJidEtUAd1o", "345164", "1671171709428")
        self.assertEqual(s, "params.cmdSet=11&params.eps=0&params.id=24&sn=123456789"
                            "&accessKey=Fp4SvIprYSDPXtYJidEtUAd1o&nonce=345164&timestamp=1671171709428")
        self.assertEqual(ecoflow.sign(params, "Fp4SvIprYSDPXtYJidEtUAd1o", "WIbFEKre0s6sLnh4ei7SPUeYnptHG6V",
                                      "345164", "1671171709428"),
                         "07c13b65e037faf3b153d51613638fa80003c4c38d2407379a7f52851af1473e")

    def test_no_params(self):
        self.assertEqual(ecoflow.sign_string({}, "AK", "1", "2"), "accessKey=AK&nonce=1&timestamp=2")


class FromLogs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._data = ecoflow.DATA
        ecoflow.DATA = self.tmp
        (self.tmp / "ecoflow").mkdir()
        rows = ["time,soc,solar_w,grid_w,battery_w,load_w"]
        for m in range(0, 30, 5):            # 12:00-12:30 UTC: 2 kW solar, battery charging 1 kW
            rows.append(f"2026-01-10T12:{m:02d}:00+00:00,{50 + m / 5},2000,0,-1000,1000")
        (self.tmp / "ecoflow" / "2026-01-10.csv").write_text("\n".join(rows) + "\n")

    def tearDown(self):
        ecoflow.DATA = self._data
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_half_hour_energy_and_soc(self):
        cfg = {**CFG, "inverter": {"provider": "ecoflow"}, "ecoflow": {"product": "powerocean"}}
        inv = ecoflow.EcoFlowInverter(cfg, {})
        slots = Period(date(2026, 1, 10), date(2026, 1, 10), "Europe/London").slots()
        fl, me = inv.flows(slots), inv.measured(slots)
        import pandas as pd
        t = pd.Timestamp("2026-01-10 12:00", tz="UTC")
        self.assertAlmostEqual(fl.loc[t, "solar_kwh"], 1.0)          # 2 kW for half an hour
        self.assertAlmostEqual(fl.loc[t, "batt_charge_kwh"], 0.5)    # PowerOcean: negative battery = charging
        self.assertAlmostEqual(fl.loc[t, "batt_discharge_kwh"], 0.0)
        self.assertEqual(me.loc[t, "soc_pct"], 50)
        self.assertTrue(fl["solar_kwh"].isna().sum() >= 47)          # no readings = unknown, not zero
        self.assertIsNone(inv.forced_export())

    def test_stream_sign_convention(self):
        cfg = {**CFG, "ecoflow": {"product": "stream"}}
        inv = ecoflow.EcoFlowInverter(cfg, {})
        slots = Period(date(2026, 1, 10), date(2026, 1, 10), "Europe/London").slots()
        import pandas as pd
        fl = inv.flows(slots).loc[pd.Timestamp("2026-01-10 12:00", tz="UTC")]
        self.assertAlmostEqual(fl["batt_discharge_kwh"], 0.5)        # STREAM: negative battery = discharging


if __name__ == "__main__":
    unittest.main()
