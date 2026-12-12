"""The "today" page for a Google Nest Hub (or any screen), run on a small computer at home.

A Raspberry Pi on the home network reads the battery/inverter directly (no cloud API calls),
serves a one-screen page, and casts it to the Hub:

  python -m home_energy.hub read      # one live reading (check the connection)
  python -m home_energy.hub serve     # read every [hub] poll_seconds and serve the page
  python -m home_energy.hub cast      # put the page on the Hub if it is idle (run every minute)
  python -m home_energy.hub devices   # list the cast devices on the network

Live sources ([hub] source), one per brand that can be read on the home network:
  "givenergy-local"  GivEnergy inverter, through its Wi-Fi/LAN dongle (Modbus TCP, port 8899).
                     Read-only: this code has no way to change a setting.
EcoFlow has no local API (its readings come only from EcoFlow's cloud), so it isn't supported here.
A new brand is a class with read() -> Reading, added to SOURCES below.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Reading:
    """One live reading. Powers in W, energies in kWh since local midnight (the inverter's day)."""
    soc_pct: float
    solar_w: float
    grid_w: float              # + export, - import
    battery_w: float           # + discharge, - charge
    load_w: float
    solar_today_kwh: float
    import_today_kwh: float
    export_today_kwh: float
    battery_charge_today_kwh: float | None = None
    battery_discharge_today_kwh: float | None = None
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


class Source:
    """A live reader. read() raises SourceError when no reading could be taken."""
    name = "none"

    def __init__(self, cfg: dict):
        self.cfg = cfg

    def read(self) -> Reading:      # pragma: no cover - interface
        raise NotImplementedError


class SourceError(RuntimeError):
    pass


SOURCES = {"givenergy-local": ("home_energy.hub.givenergy_local", "GivEnergyLocal")}


def get_source(cfg: dict) -> Source:
    import importlib
    name = cfg["hub"]["source"]
    if name not in SOURCES:
        hint = " EcoFlow has no local API, so it can't be read here." if "ecoflow" in name else ""
        raise SystemExit(f'Unknown [hub] source "{name}": use {", ".join(SOURCES)}.{hint}')
    mod, cls = SOURCES[name]
    return getattr(importlib.import_module(mod), cls)(cfg)
