"""GivEnergy plug-in: energy flows (half-month per call), per-day readings, and the forced-export
("Enable DC Discharge") setting, all through the budgeted client in home_energy.givenergy.

.env: GIVENERGY_TOKEN, GIVENERGY_SERIALS (comma-separated; order = inverter 1, 2, ...)
config: [givenergy]
"""
from __future__ import annotations

import pandas as pd

from .. import gedata
from ..givenergy import BASE, parse_points
from . import FLOWS, ForcedExport, Inverter


class _Setting(ForcedExport):
    def __init__(self, client, serial: str, setting_id: int):
        self.c, self.serial, self.sid = client, serial, setting_id

    @property
    def calls(self):
        return self.c.calls

    def _call(self, kind: str, body: dict) -> dict:
        return self.c._get(f"{BASE}/inverter/{self.serial}/settings/{self.sid}/{kind}",
                           f"GivEnergy setting {self.sid} {kind}", None, body)

    def read(self):
        return self._call("read", {"context": "home-energy"}).get("data", {}).get("value")

    def write(self, on) -> bool:
        return bool(self._call("write", {"value": on, "context": "home-energy"}).get("data", {}).get("success", True))


class GivEnergyInverter(Inverter):
    name = "givenergy"

    def fetch(self, periods, soc_days) -> dict:
        return gedata.fetch(self.cfg, self.secrets, periods, soc_days, self.allow_fetch)

    def flows(self, slots: pd.DatetimeIndex) -> pd.DataFrame:
        fl = gedata.flows(self.cfg, self.secrets, slots)
        me = gedata.measured(self.cfg, self.secrets, slots)
        out = fl.copy()
        out["solar_kwh"] = (fl["pv_home"] + fl["pv_batt"] + fl["pv_grid"]).fillna(me["solar_w"] * 0.5 / 1000)
        out["batt_charge_kwh"] = fl["pv_batt"] + fl["grid_batt"]
        out["batt_discharge_kwh"] = fl["batt_home"] + fl["batt_grid"]
        return out

    def measured(self, slots: pd.DatetimeIndex) -> pd.DataFrame:
        return gedata.measured(self.cfg, self.secrets, slots)[["soc_pct"]]

    def day_soc(self, day) -> list:
        ge = gedata._client(self.cfg, self.secrets, self.allow_fetch)
        if ge is None:
            return []
        g = self.cfg["givenergy"]
        pts = ge.day_raw(gedata._serial(self.cfg, self.secrets, "soc_inverter"), day, "inv%d" % g["soc_inverter"])
        df = parse_points(pts).dropna(subset=["soc_pct"])
        lt = df.index.tz_convert(self.cfg["site"]["timezone"]).strftime("%H:%M")
        return list(zip(lt, df["soc_pct"].astype(float)))

    def forced_export(self) -> ForcedExport | None:
        ge = gedata._client(self.cfg, self.secrets, True)
        if ge is None:
            return None
        g = self.cfg["givenergy"]
        n = g.get("forced_export_inverter", 1)
        if not 1 <= n <= len(self.secrets.serials):
            raise SystemExit(f"givenergy.forced_export_inverter = {n} but GIVENERGY_SERIALS lists {len(self.secrets.serials)}")
        return _Setting(ge, self.secrets.serials[n - 1], g.get("forced_export_setting_id", 56))
