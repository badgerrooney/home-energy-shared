"""Battery strategy simulator and hindsight optimiser."""
import unittest

import numpy as np

from home_energy import battery

CFG = {"battery": {"capacity_kwh": 15.0, "min_soc_pct": 4, "round_trip_eff": 0.9,
                   "max_charge_kw": 11, "max_discharge_kw": 11, "forced_export_max_kw": 8.5}}


def day():
    hh = np.arange(48) / 2
    off = (hh >= 23.5) | (hh < 5.5)
    L = np.where((hh >= 17) & (hh < 21), 1.2, 0.3)            # evening cooking
    S = np.where((hh >= 9) & (hh < 15), 0.4, 0.0)
    ir = np.where(off, 6.6, 36.0)
    er = np.where((hh >= 16) & (hh < 19), 30.64, np.where((hh >= 2) & (hh < 5), 4.77, 11.23))
    win = (hh >= 16) & (hh < 19)
    return L, S, off, win, ir, er


class Simulate(unittest.TestCase):
    def test_charges_to_target_and_respects_floor_and_cap(self):
        L, S, off, win, ir, er = day()
        P = battery.Params(CFG, 10)
        n = len(L)
        imp, exp, soc = battery.simulate(L, S, off, win, np.full(n, P.cap), np.full(n, P.cap * 0.4), P)
        self.assertAlmostEqual(soc[11], P.cap, delta=0.05)          # full by 05:30
        at_floor = win & (soc <= P.cap * 0.4 + 1e-6)              # the floor stops export; the house may still use the battery
        self.assertTrue(at_floor.any())
        self.assertTrue((exp[at_floor] == 0).all())
        self.assertTrue((exp <= P.xc + 1e-9).all())                 # export limit
        self.assertTrue((soc >= P.lo - 1e-9).all())

    def test_optimum_never_costs_more_than_rules(self):
        L, S, off, win, ir, er = day()
        L, S, off, win, ir, er = (np.tile(x, 3) for x in (L, S, off, win, ir, er))
        P = battery.Params(CFG, 50)
        n = len(L)
        cost = lambda r: float((r[0] * ir - r[1] * er).sum())
        rule = battery.simulate(L, S, off, win, np.full(n, P.cap), np.full(n, P.cap * 0.4), P)
        best = battery.optimise(L, S, ir, er, P)
        self.assertLessEqual(cost(best), cost(rule) + 1e-6)

    def test_stopping_charge_early_lets_battery_cover_cheap_time(self):
        L, S, off, win, ir, er = day()
        P = battery.Params(CFG, 10)
        n = len(L)
        hh = np.arange(48) / 2
        chg = off & ~((hh >= 5) & (hh < 5.5))                      # grid charging stops at 05:00
        a = battery.simulate(L, S, off, win, np.full(n, P.cap), np.full(n, P.cap), P)
        b = battery.simulate(L, S, off, win, np.full(n, P.cap), np.full(n, P.cap), P, chg)
        self.assertLess(b[2][11], a[2][11])                        # less in the battery at 05:30


if __name__ == "__main__":
    unittest.main()
