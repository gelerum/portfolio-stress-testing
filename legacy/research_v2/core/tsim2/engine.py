"""One loop for every branch; static inputs are built from a point-in-time view."""

import csv
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from t_simulation import asset_response as mvp_assets
from t_simulation import portfolio as mvp_portfolio

from .data import BRENT, HORMUZ_FLOW, WORLD_CONSUMPTION, WORLD_SUPPLY, moex_close
from .data.snapshot import Snapshot
from .modules import MVP_MODULES
from .plan import Plan
from .scenario import HISTORY_START, Scenario

STEP_FIELDS = ("date", "valuation_step")


def build_static(scenario: Scenario, snapshot: Snapshot):
    """Everything the model may know at the valuation date (known_at = start)."""
    view = snapshot.view(scenario.start)
    brent = view.history(BRENT.id, HISTORY_START, scenario.start)
    calibration, starting, purchase = {}, {}, {}
    for t in scenario.tickers:
        sid = moex_close(t).id
        prices = view.history(sid, HISTORY_START, scenario.start)
        calibration[t] = mvp_assets.calibrate(prices, brent, scenario.start, t)
        starting[t] = view.asof(sid, scenario.start, unit="RUB")
        purchase[t] = view.asof(sid, scenario.acquired_on, unit="RUB")
    static = {
        "world_baseline_supply": view.asof(WORLD_SUPPLY.id, scenario.start, unit="mb/d"),
        "world_baseline_consumption": view.asof(WORLD_CONSUMPTION.id, scenario.start, unit="mb/d"),
        "baseline_hormuz_flow": view.asof(HORMUZ_FLOW.id, scenario.start, unit="mb/d"),
        "base_brent_usd": view.asof(BRENT.id, scenario.start, unit="USD/bbl"),
        "calibration": calibration,
        "positions": [dict(p) for p in scenario.positions],
        "starting_asset_prices": starting,
        "starting_portfolio_rub": mvp_portfolio.value(scenario.positions, starting),
        **scenario.parameters,
    }
    initial = {"brent_usd": static["base_brent_usd"], "brent_mark_usd": static["base_brent_usd"],
               "asset_prices": dict(starting), "portfolio_rub": static["starting_portfolio_rub"]}
    extra = {"estimated_purchase_value_rub": mvp_portfolio.value(scenario.positions, purchase)}
    return static, initial, extra


@dataclass
class RunResult:
    scenario: Scenario
    plan: Plan
    calendar: object
    snapshot: Snapshot
    static: dict
    traces: dict          # branch -> list[state]
    actual: list          # per-day realized values (evaluation view)
    summary: dict

    def manifest(self):
        return {
            "scenario": self.scenario.name, "branches": {b: [e.__dict__ for e in evs]
                                                         for b, evs in self.scenario.branches.items()},
            "parameters": self.scenario.parameters, "known_at": self.scenario.start.isoformat(),
            "snapshot": {"path": str(self.snapshot.root), "digest": self.snapshot.digest},
            "calendar": self.calendar.describe(), "plan": self.plan.describe(),
            "calibration": self.static["calibration"],
            "references": {k: self.static[k] for k in ("world_baseline_supply", "world_baseline_consumption",
                                                       "baseline_hormuz_flow", "base_brent_usd")},
            "summary": self.summary,
        }


def simulate(scenario: Scenario, snapshot: Snapshot, calendar, modules=MVP_MODULES) -> RunResult:
    static, initial, extra = build_static(scenario, snapshot)
    plan = Plan(modules, static=static.keys(), step=(*STEP_FIELDS, *Scenario.driver_fields()),
                initial=initial.keys())
    Plan.check_values(static, plan.static, "Статические входы")
    Plan.check_values(initial, plan.initial, "Начальное состояние")

    traces = {}
    for branch in scenario.branches:
        previous, rows = dict(initial), []
        for day in scenario.days():
            step = {"date": day, "valuation_step": day > scenario.start and calendar.is_session(day),
                    **scenario.drivers(branch, day)}
            Plan.check_values(step, plan.step, f"{branch} {day}")
            state = plan.step_once(static, step, previous)
            rows.append(state)
            previous = state
        traces[branch] = rows

    realized = snapshot.evaluation_view()
    actual = []
    for day in scenario.days():
        prices = {t: realized.asof(moex_close(t).id, day) for t in scenario.tickers}
        brent = realized.history(BRENT.id, day, day).get(day)
        actual.append({"date": day, "portfolio_rub": mvp_portfolio.value(scenario.positions, prices),
                       "brent_usd": brent, "prices": prices})

    start_value = static["starting_portfolio_rub"]
    summary = {"starting_value_rub": start_value, **extra,
               **{f"{b}_value_rub": t[-1]["portfolio_rub"] for b, t in traces.items()},
               "actual_value_rub": actual[-1]["portfolio_rub"],
               "actual_vs_start_pct": (actual[-1]["portfolio_rub"] / start_value - 1) * 100}
    if {"base", "stress"} <= traces.keys():
        summary["stress_vs_base_rub"] = summary["stress_value_rub"] - summary["base_value_rub"]
        summary["stress_vs_start_pct"] = (summary["stress_value_rub"] / start_value - 1) * 100
    return RunResult(scenario, plan, calendar, snapshot, static, traces, actual, summary)


DAILY_FIELDS = ("valuation_step", "closure_fraction", "compensation_mbd", "gross_supply_loss",
                "supply_compensation", "available_oil_supply", "supply_ratio", "modeled_oil_demand",
                "brent_usd", "brent_return_for_assets", "portfolio_rub", "portfolio_daily_pnl_rub",
                "portfolio_pnl_rub")


def write(result: RunResult, root: Path) -> Path:
    out = Path(root) / datetime.now(UTC).strftime("%Y-%m-%d_%H-%M-%S_%f")
    out.mkdir(parents=True)
    with (out / "daily.csv").open("w", newline="", encoding="utf-8") as handle:
        w = csv.writer(handle)
        w.writerow(["date", "branch", *DAILY_FIELDS, "actual_brent_usd", "actual_portfolio_rub"])
        for branch, rows in result.traces.items():
            for row, act in zip(rows, result.actual):
                w.writerow([row["date"], branch, *(row[f] for f in DAILY_FIELDS),
                            act["brent_usd"], act["portfolio_rub"]])
    with (out / "positions.csv").open("w", newline="", encoding="utf-8") as handle:
        w = csv.writer(handle)
        w.writerow(["date", "branch", "ticker", "quantity", "price_rub", "daily_return", "pnl_rub", "actual_price_rub"])
        for branch, rows in result.traces.items():
            for row, act in zip(rows, result.actual):
                for v in row["position_valuations"]:
                    w.writerow([row["date"], branch, v["ticker"], v["quantity"], v["price_rub"],
                                v["daily_return"], v["pnl_rub"], act["prices"][v["ticker"]]])
    (out / "run.json").write_text(json.dumps(result.manifest(), ensure_ascii=False, indent=1, default=str),
                                  encoding="utf-8")
    return out
