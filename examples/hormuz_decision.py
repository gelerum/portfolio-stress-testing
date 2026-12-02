"""Offline Stage 3 acceptance example; synthetic prices, positions and macro history."""

import argparse
import hashlib
import json
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from demo_portfolios import make_portfolios
from engine_snapshot import Binding, prepare_engine_inputs
from hormuz_fixture import FLOW, TICKERS
from scenario_runner import LIBRARY, load_suite, pinned_modules
from simulation_engine import simulate

REVIEW = LIBRARY.parents[2] / "review-agent"
START = date(2026, 2, 26)
FIRST = date(2024, 1, 1)
MARK_DAY = START - timedelta(days=1)
MARKS = {ticker: 100 if ticker == "SBMM" else 80 for ticker in TICKERS}
SOURCE = "synthetic:hormuz-decision-v1"
PORTFOLIO = {"id": "portfolio", "version": 3,
             "sha256": "97f841a26ccae9825fbc6ddf125b62a3216c533be1de520a95a56faad5fc6e7c"}


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def fixture_archive():
    marks = [MARK_DAY - timedelta(days=i) for i in reversed(range(31))]
    shocks = [(-1 if i % 2 == 0 else 1) / 8 for i in range(30)]

    def prices(last, beta):
        output = [last]
        for change in reversed(shocks):
            output.append(output[-1] / (1 + beta * change))
        return list(reversed(output))

    def series(unit, frequency, days, values):
        return [{"provider": "synthetic", "source_url": SOURCE, "unit": unit,
                 "frequency": frequency, "published_at": None, "params": {},
                 "observations": [[day.isoformat(), value, day.isoformat(), None]
                                  for day, value in zip(days, values, strict=True)]}]

    data = {
        "fred.brent_spot": series("USD/bbl", "daily", [d - timedelta(days=1) for d in marks], prices(80, 1)),
        "eia.steo.world_supply": series(FLOW, "monthly", [date(2026, 2, 1)], [100]),
        "eia.hormuz_oil_flow": series(FLOW, "quarterly", [date(2025, 10, 1)], [20]),
    }
    for ticker, mark in MARKS.items():
        beta = {"SBMM": 0, "SBER": 1}.get(ticker, 2)
        data[f"moex.close.{ticker}"] = series("RUB", "session", marks, prices(mark, beta))
    return {"schema_version": 1, "start": "2022-01-01", "through": MARK_DAY.isoformat(), "series": data}


def prepare():
    suite, fixture = load_suite(REVIEW / "scenarios/hormuz-portfolio/v3/suite.json")
    refs = [*suite["dependencies"], PORTFOLIO]
    spec = suite["specification"]
    spec["modules"] = pinned_modules(refs)
    closure = spec["drivers"]["closure_active"]
    spec["drivers"]["closure_active"] = {"default": False}
    bindings = {alias: Binding(row["dataset"], row["unit"], (1,) if alias == "hormuz_flow" else (),
                               alias == "hormuz_flow") for alias, row in fixture["series"].items()}
    latest = {"brent": Binding("fred.brent_spot", "USD/bbl"),
              "supply": Binding("eia.steo.world_supply", FLOW),
              **{t: Binding(f"moex.close.{t}", "RUB/share") for t in TICKERS}}
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "history.json"
        path.write_bytes(encoded(fixture_archive()))
        with patch.dict("os.environ", {"MARKET_DATA_HISTORY_PATH": str(path)}):
            snapshot, values = prepare_engine_inputs(bindings, latest, history_start=FIRST, simulation_start=START)
    spec["drivers"]["base_brent_usd"] = {"default": values["brent"]["value"]}
    spec["drivers"]["world_baseline_supply"] = {"default": values["supply"]["value"]}
    for field in ("brent_usd", "last_traded_brent_usd"):
        spec["initial"][field] = [values["brent"]["value"]]
    for ticker in TICKERS:
        mark = values[ticker]["value"]
        spec["drivers"][f"starting_asset_price_{ticker}"] = {"default": mark}
        spec["initial"][f"asset_price_{ticker}"] = [mark]
    return spec, closure, refs, snapshot


def compare(spec, closure, snapshot, raw):
    portfolio = json.loads(raw)
    holdings = {p["ticker"]: float(p["quantity"]) for p in portfolio["positions"]}
    base, stress = deepcopy(spec), deepcopy(spec)
    for branch in (base, stress):
        for ticker in TICKERS:
            branch["drivers"][f"quantity_{ticker}"] = {"default": holdings.get(ticker, 0)}
    stress["drivers"]["closure_active"] = closure
    paths = [simulate(encoded(branch), snapshot).days for branch in (base, stress)]
    if closure == {"default": False} and paths[0] != paths[1]:
        raise ValueError("zero shock changed a trajectory")
    points = []
    capital = float(portfolio["total_positions_value"])
    peak_base = peak_stress = capital
    for b, s in zip(*paths, strict=True):
        if b.day != s.day:
            raise ValueError("branch date mismatch")
        vb, vs = b.values["portfolio_rub"], s.values["portfolio_rub"]
        peak_base, peak_stress = max(peak_base, vb), max(peak_stress, vs)
        contributions = {t: s.values[f"position_value_{t}"] - b.values[f"position_value_{t}"] for t in holdings}
        if abs(sum(contributions.values()) - (vs - vb)) > 1e-6:
            raise ValueError("position contributions do not reconcile")
        points.append({"date": str(b.day), "base_rub": vb, "stress_rub": vs, "delta_rub": vs - vb,
                       "delta_pct_of_start": 100 * (vs - vb) / capital,
                       "base_drawdown_pct": 100 * (1 - vb / peak_base),
                       "stress_drawdown_pct": 100 * (1 - vs / peak_stress), "contributions_rub": contributions})
    return {"portfolio_sha256": hashlib.sha256(raw).hexdigest(), "series": points,
            "worst_vs_base": min(points, key=lambda point: point["delta_rub"]),
            "worst_drawdown": max(points, key=lambda point: point["stress_drawdown_pct"])}


def run():
    spec, closure, refs, snapshot = prepare()
    stamp = f"{START}T00:00:00Z"
    portfolios = make_portfolios({t: {"close_rub": str(v), "source": SOURCE,
                                   "available_at": stamp, "instrument_uid": f"synthetic-{t}"}
                                for t, v in MARKS.items()}, stamp)
    variants = {
        "three-day-starts-on-session": closure,
        "two-day-between-sessions": {"default": False, "periods": [
            {"start": "2026-02-28", "end": "2026-03-01", "value": True},
        ]},
        "zero-shock": {"default": False},
    }
    results = {}
    for variant, driver in variants.items():
        runs = {name: compare(spec, driver, snapshot, raw) for name, raw in portfolios.items()}
        hold, shift = (runs[key]["series"][-1] for key in ("oil", "oil-rebalanced"))
        results[variant] = {"closure": driver, "runs": runs,
                            "shift_minus_hold": {key: shift[key] - hold[key] for key in
                                                 ("base_rub", "stress_rub", "delta_rub")}}
    return {"source": SOURCE, "snapshot_sha256": hashlib.sha256(snapshot).hexdigest(), "modules": refs,
            "variants": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = json.dumps(run(), indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    else:
        print(report, end="")
