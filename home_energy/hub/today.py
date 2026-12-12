"""Today's running totals and cost, kept in <instance>/data/hub/today.json.

The inverter's own day counters give the energy; the cost is built up reading by reading: each
new kWh imported (or exported) is priced at the rate of the half-hour it was seen in. If the Pi
was off for a while, energy from the gap is priced at the rate when it came back.
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from . import Reading


class Today:
    def __init__(self, path: Path):
        self.path = path
        try:
            self.st = json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            self.st = {}

    def update(self, r: Reading, now: pd.Timestamp, import_p: float, export_p: float) -> dict:
        day = now.date().isoformat()
        st = self.st
        if st.get("date") != day:
            if st:   # yesterday ran: the inverter resets its counters at its own midnight
                reset_i = r.import_today_kwh < st.get("imp", 0) or r.import_today_kwh == 0
                reset_e = r.export_today_kwh < st.get("exp", 0) or r.export_today_kwh == 0
                base_i = 0.0 if reset_i else r.import_today_kwh
                base_e = 0.0 if reset_e else r.export_today_kwh
                since = None
            else:    # first run: energy before now can't be priced
                base_i, base_e, since = r.import_today_kwh, r.export_today_kwh, now.strftime("%H:%M")
            st = self.st = {"date": day, "imp": base_i, "exp": base_e, "cost_p": 0.0, "earn_p": 0.0, "since": since}
        d_imp = r.import_today_kwh - st["imp"]
        d_exp = r.export_today_kwh - st["exp"]
        if d_imp < 0:                    # inverter counter reset after our midnight
            d_imp = r.import_today_kwh
        if d_exp < 0:
            d_exp = r.export_today_kwh
        st["cost_p"] += d_imp * import_p
        st["earn_p"] += d_exp * export_p
        st["imp"], st["exp"] = r.import_today_kwh, r.export_today_kwh
        self.save()
        return {"import_cost_gbp": round(st["cost_p"] / 100, 2), "export_earned_gbp": round(st["earn_p"] / 100, 2),
                "net_gbp": round((st["cost_p"] - st["earn_p"]) / 100, 2), "since": st.get("since")}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.st))
        tmp.replace(self.path)
