"""Core v2 tests (stdlib unittest; no extra deps).

.venv/bin/python -m unittest discover -s research_v2/core/tests -v
"""

import copy
import csv
import json
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
ROOT = CORE.parents[2]
sys.path.insert(0, str(CORE))

from tsim2 import fields  # noqa: E402
from tsim2.calendar import SessionCalendar, WeekdayCalendar  # noqa: E402
from tsim2.data import (BRENT, Availability, LookAheadError, Observation, Series, SeriesSpec,  # noqa: E402
                        Snapshot, moex_close)
from tsim2.engine import simulate  # noqa: E402
from tsim2.modules import MVP_MODULES, OIL_PRICE, STRAIT_SUPPLY  # noqa: E402
from tsim2.plan import Module, Plan, PlanError  # noqa: E402
from tsim2.scenario import ScenarioError, parse  # noqa: E402

SNAPSHOT = CORE / "snapshots" / "2026-11-20"
MVP_RUN = ROOT / "services" / "simulation" / "runs" / "2026-11-21_10-46-15"
SCENARIO = json.loads((CORE / "scenarios" / "hormuz_mvp.json").read_text())


class GoldenMvp(unittest.TestCase):
    """v2 + WeekdayCalendar must reproduce the archived MVP run."""

    @classmethod
    def setUpClass(cls):
        cls.result = simulate(parse(SCENARIO), Snapshot.load(SNAPSHOT), WeekdayCalendar())
        cls.mvp = json.loads((MVP_RUN / "run.json").read_text())
        with (MVP_RUN / "daily.csv").open() as handle:
            cls.daily = list(csv.DictReader(handle))

    def test_calibration(self):
        for t, m in self.mvp["calibration"].items():
            got = self.result.static["calibration"][t]
            self.assertEqual(got["observations"], m["observations"], t)
            self.assertAlmostEqual(got["alpha"], m["alpha"], places=12, msg=t)
            self.assertAlmostEqual(got["beta_oil"], m["beta_oil"], places=12, msg=t)

    def test_references(self):
        ref = self.mvp["oil_reference"]
        s = self.result.static
        self.assertAlmostEqual(s["world_baseline_supply"], ref["world_supply"], places=9)
        self.assertAlmostEqual(s["world_baseline_consumption"], ref["world_consumption"], places=9)
        self.assertAlmostEqual(s["baseline_hormuz_flow"], ref["hormuz_flow"], places=9)
        self.assertAlmostEqual(s["base_brent_usd"], self.mvp["base_brent_usd"], places=9)

    def test_daily_paths(self):
        for row in self.daily:
            state = next(r for r in self.result.traces[row["branch"]] if r["date"].isoformat() == row["date"])
            for f in ("brent_usd", "portfolio_rub", "supply_ratio", "modeled_oil_demand"):
                self.assertAlmostEqual(state[f], float(row[f]), delta=1e-9 * abs(float(row[f])),
                                       msg=f"{row['date']} {row['branch']} {f}")

    def test_summary(self):
        for k, v in self.mvp["summary"].items():
            self.assertAlmostEqual(self.result.summary[k], v, delta=1e-8 * max(1, abs(v)), msg=k)


class Compiler(unittest.TestCase):
    STATIC = ("world_baseline_supply", "baseline_hormuz_flow", "base_brent_usd", "oil_demand_elasticity")
    STEP = ("closure_fraction", "compensation_mbd")

    def plan(self, modules, static=STATIC, step=STEP, initial=("brent_usd",)):
        return Plan(modules, static, step, initial)

    def test_valid(self):
        p = self.plan([OIL_PRICE, STRAIT_SUPPLY])
        self.assertEqual([m.name for m in p.modules], ["strait_supply", "oil_price_equilibrium"])

    def test_unregistered_field(self):
        bad = Module("x", "1", ("supply_ratio",), ("mystery",), lambda i, p: {"mystery": 1})
        with self.assertRaisesRegex(fields.FieldError, "mystery"):
            self.plan([STRAIT_SUPPLY, bad])

    def test_two_producers(self):
        dup = Module("dup", "1", ("supply_ratio",), ("brent_usd",), lambda i, p: {})
        with self.assertRaisesRegex(PlanError, "несколько источников"):
            self.plan([STRAIT_SUPPLY, OIL_PRICE, dup])

    def test_missing_input(self):
        with self.assertRaisesRegex(PlanError, "не хватает поля supply_ratio"):
            self.plan([OIL_PRICE])

    def test_cycle(self):
        a = Module("a", "1", ("brent_mark_usd",), ("brent_return_for_assets",), lambda i, p: {})
        b = Module("b", "1", ("brent_return_for_assets",), ("brent_mark_usd",), lambda i, p: {})
        with self.assertRaisesRegex(PlanError, "Цикл"):
            self.plan([a, b], initial=())

    def test_lag_breaks_cycle_but_needs_initial(self):
        with self.assertRaisesRegex(PlanError, "нет начального значения"):
            self.plan([STRAIT_SUPPLY, OIL_PRICE], initial=())

    def test_unused_initial(self):
        with self.assertRaisesRegex(PlanError, "без лаговых потребителей"):
            self.plan([STRAIT_SUPPLY, OIL_PRICE], initial=("brent_usd", "portfolio_rub"))

    def test_contract_violation_at_runtime(self):
        liar = Module("strait_supply", "x", STRAIT_SUPPLY.requires, STRAIT_SUPPLY.provides,
                      lambda i, p: {"supply_ratio": 0.5})
        p = self.plan([liar, OIL_PRICE])
        static = {"world_baseline_supply": 100.0, "baseline_hormuz_flow": 20.0, "base_brent_usd": 70.0,
                  "oil_demand_elasticity": 0.5}
        with self.assertRaisesRegex(PlanError, "нарушил контракт"):
            p.step_once(static, {"closure_fraction": 1.0, "compensation_mbd": 0.0}, {"brent_usd": 70.0})

    def test_range_violation_at_runtime(self):
        p = self.plan([STRAIT_SUPPLY, OIL_PRICE])
        static = {"world_baseline_supply": 10.0, "baseline_hormuz_flow": 20.0, "base_brent_usd": 70.0,
                  "oil_demand_elasticity": 0.5}
        with self.assertRaisesRegex(fields.FieldError, "available_oil_supply"):
            p.step_once(static, {"closure_fraction": 1.0, "compensation_mbd": 0.0}, {"brent_usd": 70.0})

    def test_compensation_capped_by_loss(self):
        out = STRAIT_SUPPLY.compute({"world_baseline_supply": 100.0, "baseline_hormuz_flow": 20.0,
                                     "closure_fraction": 0.1, "compensation_mbd": 5.0}, {})
        self.assertEqual(out["supply_compensation"], 2.0)
        self.assertEqual(out["supply_ratio"], 1.0)


class ScenarioValidation(unittest.TestCase):
    def bad(self, mutate, pattern):
        data = copy.deepcopy(SCENARIO)
        mutate(data)
        with self.assertRaisesRegex(ScenarioError, pattern):
            parse(data)

    def test_ok(self):
        s = parse(SCENARIO)
        self.assertEqual(s.drivers("stress", date(2026, 2, 27))["closure_fraction"], 0.0)
        self.assertEqual(s.drivers("stress", date(2026, 2, 28))["closure_fraction"], 1.0)
        self.assertEqual(s.drivers("base", date(2026, 3, 5))["closure_fraction"], 0.0)

    def test_unknown_top_key(self):
        self.bad(lambda d: d.update(mode="stress_test"), "лишние ключи")

    def test_unknown_event(self):
        self.bad(lambda d: d["branches"]["stress"].append({"type": "meteor", "start": "2026-03-01"}),
                 "неизвестный тип")

    def test_event_param_range(self):
        self.bad(lambda d: d["branches"]["stress"][0].update(closure_fraction=1.5), "closure_fraction")

    def test_event_unknown_param(self):
        self.bad(lambda d: d["branches"]["stress"][0].update(severity=0.3), "лишние ключи")

    def test_elasticity_range(self):
        self.bad(lambda d: d["parameters"].update(oil_demand_elasticity=0.0), "oil_demand_elasticity")

    def test_overlap(self):
        self.bad(lambda d: d["branches"]["stress"].append(
            {"type": "strait_closure", "start": "2026-03-05", "closure_fraction": 0.5}), "пересекается")

    def test_event_before_start(self):
        self.bad(lambda d: d["branches"]["stress"][0].update(start="2026-02-20"), "после даты оценки")

    def test_duplicate_ticker(self):
        self.bad(lambda d: d["portfolio"].append({"ticker": "SBER", "quantity": 2}), "дважды")


class DataLayer(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        spec = SeriesSpec("test.lagged", "USD/bbl", "daily", "none", "test", Availability(lag_days=1))
        obs = [Observation(date(2026, 1, d), float(d), date(2026, 1, d + 1)) for d in range(1, 10)]
        self.snap = Snapshot.write(self.tmp / "s", [Series(spec, obs)])

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_point_in_time(self):
        view = self.snap.view(date(2026, 1, 5))
        self.assertEqual(view.asof("test.lagged", date(2026, 1, 5)), 4.0)   # d=5 known only on 6th
        self.assertEqual(max(view.history("test.lagged")), date(2026, 1, 4))

    def test_lookahead_rejected(self):
        with self.assertRaises(LookAheadError):
            self.snap.view(date(2026, 1, 5)).history("test.lagged", end=date(2026, 1, 8))

    def test_tamper_detected(self):
        path = self.tmp / "s" / "test.lagged.csv"
        path.write_text(path.read_text().replace("3.0", "300.0"))
        with self.assertRaisesRegex(ValueError, "sha256"):
            Snapshot.load(self.tmp / "s")

    def test_unit_checked(self):
        with self.assertRaisesRegex(ValueError, "единица"):
            self.snap.view(date(2026, 1, 5)).asof("test.lagged", date(2026, 1, 5), unit="RUB")

    def test_real_snapshot_rules(self):
        snap = Snapshot.load(SNAPSHOT)
        self.assertEqual(snap.manifest["series"][BRENT.id]["spec"]["availability"]["lag_days"], 1)
        view = snap.view(date(2026, 2, 24))
        self.assertLess(max(view.history(BRENT.id)), date(2026, 2, 24))


class Calendars(unittest.TestCase):
    def test_weekend_sessions_and_holidays(self):
        snap = Snapshot.load(SNAPSHOT)
        cal = SessionCalendar(snap.evaluation_view(), [moex_close(t).id for t in ("SBER", "LKOH", "GAZP")])
        self.assertTrue(cal.is_session(date(2026, 2, 28)))    # Saturday session
        self.assertFalse(cal.is_session(date(2026, 1, 1)))    # holiday on a weekday
        self.assertFalse(WeekdayCalendar().is_session(date(2026, 2, 28)))

    def test_all_branches_share_loop(self):
        data = copy.deepcopy(SCENARIO)
        data["branches"]["partial"] = [{"type": "strait_closure", "start": "2026-02-28",
                                        "closure_fraction": 0.5, "compensation_mbd": 2.6}]
        r = simulate(parse(data), Snapshot.load(SNAPSHOT), WeekdayCalendar())
        brent = {b: t[-1]["brent_usd"] for b, t in r.traces.items()}
        self.assertLess(brent["base"], brent["partial"])
        self.assertLess(brent["partial"], brent["stress"])


if __name__ == "__main__":
    unittest.main()
