"""Regression: local time must stay time-zone aware (a .values bug shifted summer windows an hour)."""
import unittest
from datetime import date
from pathlib import Path

from home_energy.config import Period, load_config
from home_energy.octopus import tariff_frame

CFG = load_config(Path(__file__).resolve().parent.parent / "config.default.toml")


class LocalTime(unittest.TestCase):
    def test_summer_and_winter_cheap_window(self):
        for d in (date(2026, 7, 15), date(2026, 1, 15)):
            tf = tariff_frame(Period(d, d, "Europe/London").slots(), CFG)
            lt = tf["local_time"]
            self.assertIsNotNone(lt.dt.tz, d)
            cheap = set(lt[tf["is_offpeak"]].dt.strftime("%H:%M"))
            self.assertIn("23:30", cheap)
            self.assertIn("05:00", cheap)
            self.assertNotIn("05:30", cheap)
            self.assertNotIn("23:00", cheap)


if __name__ == "__main__":
    unittest.main()
