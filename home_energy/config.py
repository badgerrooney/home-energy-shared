"""Configuration, secrets and where each household's files live.

Code and generic defaults live in the repository; everything about one household lives in
its own *instance folder*, outside the repository, chosen by the HOME_ENERGY_DIR environment
variable (default: ./instance next to the code, which git ignores):

    <instance>/config.toml   only the settings that differ from config.default.toml
    <instance>/.env          secrets: API keys, account numbers, meter and device serials, location
    <instance>/cache/        API responses
    <instance>/data/         things you add (e.g. Axle events) and service state
    <instance>/output/       reports, logs

Secrets are never printed.
"""
from __future__ import annotations

import copy
import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib

ROOT = Path(__file__).resolve().parent.parent          # the code
DEFAULTS = ROOT / "config.default.toml"
INSTANCE = Path(os.environ.get("HOME_ENERGY_DIR") or ROOT / "instance").expanduser().resolve()
CACHE = INSTANCE / "cache"
OUTPUT = INSTANCE / "output"
DATA = INSTANCE / "data"

SECRET_KEYS = [
    "OCTOPUS_API_KEY", "OCTOPUS_ACCOUNT", "IMPORT_MPAN", "IMPORT_SERIAL",
    "EXPORT_MPAN", "EXPORT_SERIAL", "GIVENERGY_TOKEN", "GIVENERGY_SERIALS",
    "ECOFLOW_ACCESS_KEY", "ECOFLOW_SECRET_KEY", "ECOFLOW_SERIALS",
    "AXLE_TOKEN", "LAT", "LON",
]


class Secrets(dict):
    """dict that refuses to show its values."""

    def __repr__(self) -> str:
        return f"Secrets({', '.join(sorted(self))})"

    __str__ = __repr__

    def require(self, *keys: str) -> None:
        missing = [k for k in keys if not self.get(k)]
        if missing:
            raise SystemExit(f"Missing in {INSTANCE / '.env'}: {', '.join(missing)} (see .env.example)")

    @property
    def serials(self) -> list[str]:
        return [s.strip() for s in self.get("GIVENERGY_SERIALS", "").split(",") if s.strip()]


def load_secrets(path: Path | None = None) -> Secrets:
    """The instance's .env (or secrets.env: Finder won't create names starting with a dot)."""
    env = Secrets()
    if path is None:
        path = next((p for p in (INSTANCE / ".env", INSTANCE / "secrets.env") if p.exists()), INSTANCE / ".env")
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    for k in SECRET_KEYS:
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def _merge(base: dict, over: dict) -> dict:
    """Deep-merge tables; any other value (including lists) in `over` replaces the default."""
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def load_config(path: Path | str | None = None) -> dict:
    """config.default.toml, overlaid with the instance's config.toml (or `path`)."""
    with open(DEFAULTS, "rb") as f:
        cfg = tomllib.load(f)
    over = Path(path) if path else INSTANCE / "config.toml"
    if over.exists() and over.resolve() != DEFAULTS.resolve():
        with open(over, "rb") as f:
            cfg = _merge(cfg, tomllib.load(f))
    return cfg


def parse_hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


@dataclass
class Period:
    start: date  # inclusive local date
    end: date    # inclusive local date
    tz: str

    @property
    def start_utc(self) -> pd.Timestamp:
        return pd.Timestamp(datetime.combine(self.start, time())).tz_localize(self.tz).tz_convert("UTC")

    @property
    def end_utc(self) -> pd.Timestamp:  # exclusive
        nxt = self.end + timedelta(days=1)
        return pd.Timestamp(datetime.combine(nxt, time())).tz_localize(self.tz).tz_convert("UTC")

    def slots(self) -> pd.DatetimeIndex:
        """Half-hour slot starts, UTC. DST days get 46/50 slots automatically."""
        return pd.date_range(self.start_utc, self.end_utc, freq="30min", inclusive="left")

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def local_dates(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range(self.days)]
