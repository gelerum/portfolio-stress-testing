"""Offline close-price comparison of five LKOH/SBMM rebalancing policies."""

import argparse
import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import date
from itertools import pairwise
from math import fsum, isfinite
from pathlib import Path

START_RUB = 1_000_000
INITIAL = 0.8
TARGET = 0.6
BAND = 0.05
COSTS_BP = (0, 10, 30)
STRATEGIES = ("hold", "upfront", "staggered", "monthly", "drift-band")
WINDOWS = [(f"{year}-H{half}", date(year, month, 1), date(year, end_month, end_day))
           for year, half, month, end_month, end_day in (
               (2023, 2, 7, 12, 31), (2024, 1, 1, 6, 30), (2024, 2, 7, 12, 31),
               (2025, 1, 1, 6, 30), (2025, 2, 7, 12, 31), (2026, 1, 1, 6, 30))]


@dataclass(frozen=True)
class Mark:
    day: str
    oil: float
    fund: float
    known_date: str  # End of archive date for information-availability purposes.


def order(strategy, index, mark, previous, quantities, cash):
    if strategy == "hold":
        return None
    if strategy == "staggered":
        steps = {0: 1, 5: 2, 10: 3}
        return INITIAL + (TARGET - INITIAL) * (steps[index] / 3) if index in steps else None
    if index == 0:
        return TARGET
    if strategy == "monthly" and previous.day[:7] != mark.day[:7]:
        return TARGET
    if strategy == "drift-band" and previous.known_date < mark.day:
        oil, fund = previous.oil * quantities[0], previous.fund * quantities[1]
        if abs(oil / (oil + fund + cash) - TARGET) > BAND:
            return TARGET
    return None


def rebalance(oil, fund, weight, cost):
    """Solve for the target on net wealth, paying proportionally on both traded legs."""
    value = oil + fund
    gap = weight * value - oil
    buy = gap >= 0
    skew = (1 - 2 * weight) if buy else (2 * weight - 1)
    turnover = 2 * abs(gap) / (1 - cost * skew)
    fee = cost * turnover
    net = value - fee
    return net * weight, net * (1 - weight), turnover, fee


def fixed_order(values, cash, prices, target, cost):
    """Size both legs once at the signal mark, including existing cash and fees."""
    weights = (target, 1 - target)
    wealth = fsum((*values, cash))
    low, high = 0.0, wealth
    for _ in range(52):
        net = (low + high) / 2
        trades = fsum(abs(net * w - v) for w, v in zip(weights, values, strict=True))
        if net + cost * trades <= wealth:
            low = net
        else:
            high = net
    return tuple((low * w - v) / p for w, v, p in zip(weights, values, prices, strict=True))


def fill_order(order_qty, quantities, cash, prices, cost):
    """Execute sales first; scale purchases pro rata only if cash is insufficient."""
    sales = tuple(min(q, max(0.0, -n)) for q, n in zip(quantities, order_qty, strict=True))
    buys = tuple(max(0.0, n) for n in order_qty)
    sells_rub = fsum(q * p for q, p in zip(sales, prices, strict=True))
    buy_rub = fsum(q * p for q, p in zip(buys, prices, strict=True))
    cash += sells_rub * (1 - cost)
    scale = min(1.0, cash / (buy_rub * (1 + cost))) if buy_rub else 1.0
    spent = buy_rub * scale
    new_qty = tuple(q - s + b * scale for q, s, b in zip(quantities, sales, buys, strict=True))
    partial = (buy_rub - spent > 1e-8 or any(-n - s > 1e-12 for n, s in zip(order_qty, sales, strict=True)))
    turnover = sells_rub + spent
    return new_qty, max(0.0, cash - spent * (1 + cost)), turnover, cost * turnover, partial


def replay(marks, strategy, cost_bp, *, execution="target-at-close", execution_costs_bp=None):
    """Optional per-date total fees are known before sizing the order."""
    if execution not in ("target-at-close", "fixed-quantity"):
        raise ValueError("unsupported execution model")
    if strategy not in STRATEGIES or not isfinite(cost_bp) or not 0 <= cost_bp <= 100:
        raise ValueError("unsupported policy or fee (expected 0–100 bp per leg)")
    if (not marks or any(not isfinite(p) or p <= 0 for m in marks for p in (m.oil, m.fund))
            or any(m.known_date < m.day for m in marks)
            or any(a.day >= b.day for a, b in pairwise(marks))):
        raise ValueError("expected strictly ordered positive marks and valid availability dates")
    if strategy == "staggered" and len(marks) < 11:
        raise ValueError("not enough common closes to complete the staged policy")
    schedule = execution_costs_bp or {}
    if schedule.keys() - {m.day for m in marks} or any(not isfinite(bp) or not 0 <= bp <= 100 for bp in schedule.values()):
        raise ValueError("execution fees require observed dates and 0–100 bp per leg")
    quantities = (START_RUB * INITIAL / marks[0].oil, START_RUB * (1 - INITIAL) / marks[0].fund)
    series = []
    peak = START_RUB
    unavailable_drift_signals = unavailable_orders = 0
    cash = 0.0
    for i, mark in enumerate(marks):
        previous = marks[i - 1] if i else None
        if strategy == "drift-band" and previous is not None and previous.known_date >= mark.day:
            unavailable_drift_signals += 1
        weight = order(strategy, i, mark, previous, quantities, cash)
        prices = mark.oil, mark.fund
        oil, fund = quantities[0] * mark.oil, quantities[1] * mark.fund
        before = oil + fund + cash
        turnover = fee = 0.0
        partial, order_qty = False, None
        if weight is not None:
            cost = schedule.get(mark.day, cost_bp) / 10_000
            if execution == "fixed-quantity" and previous is not None:
                if previous.known_date >= mark.day:
                    unavailable_orders += 1
                    weight = None
                else:
                    prior = previous.oil, previous.fund
                    values = tuple(q * p for q, p in zip(quantities, prior, strict=True))
                    order_qty = fixed_order(values, cash, prior, weight, cost)
                    quantities, cash, turnover, fee, partial = fill_order(
                        order_qty, quantities, cash, prices, cost)
                    oil, fund = quantities[0] * mark.oil, quantities[1] * mark.fund
            else:
                # Identical shared opening reset in both arms: the initial weights are defined at this mark.
                oil, fund, turnover, fee = rebalance(oil, fund, weight, cost)
                quantities = oil / mark.oil, fund / mark.fund
        value = oil + fund + cash
        peak = max(peak, value)
        row = {"date": mark.day, "value_before_trade_rub": before, "value_rub": value,
               "oil_value_rub": oil, "fund_value_rub": fund, "cash_rub": cash, "partial_fill": partial,
               "oil_weight": oil / value, "drawdown_pct": 100 * (1 - value / peak),
               "turnover_rub": turnover, "fee_rub": fee, "target_oil_weight": weight}
        if order_qty is not None:
            row["order_quantity"] = order_qty
        if previous is not None and weight is not None and (strategy == "drift-band" or order_qty is not None):
            row["signal_date"] = previous.day
        series.append(row)
    return {"series": series, "end_rub": series[-1]["value_rub"],
            "max_drawdown_pct": max(p["drawdown_pct"] for p in series),
            "turnover_rub": fsum(p["turnover_rub"] for p in series),
            "fees_rub": fsum(p["fee_rub"] for p in series),
            "rebalance_count": sum(p["turnover_rub"] > 1e-8 for p in series),
            "partial_fills": sum(p["partial_fill"] for p in series),
            "unavailable_orders": unavailable_orders, "unavailable_drift_signals": unavailable_drift_signals}


def load_window(archive, start, end):
    from history import read_series

    sources = [read_series(archive, "moex.close." + ticker, start, end, end) for ticker in ("LKOH", "SBMM")]
    left, right = ({r["date"]: r for r in series["observations"]} for series in sources)
    common = sorted(left.keys() & right.keys())
    marks = [Mark(day, left[day]["value"], right[day]["value"],
                  max(left[day]["available_at"], right[day]["available_at"])) for day in common]
    return marks, {"source_urls": [r["source_url"] for r in sources],
                   "lkoh_only_dates": sorted(left.keys() - right.keys()),
                   "sbmm_only_dates": sorted(right.keys() - left.keys())}


def hypothesis_checks(windows):
    less_drawdown, less_turnover, fee_changes_winner = [], [], []

    def winners(rows):
        top = max(strategy["end_rub"] for strategy in rows.values())
        return {name for name, strategy in rows.items() if top - strategy["end_rub"] <= 0.01}

    for name, window in windows.items():
        all_costs = window["strategies_by_cost_bp"]
        rows = all_costs["10"]
        if rows["hold"]["max_drawdown_pct"] - rows["upfront"]["max_drawdown_pct"] > 1e-6:
            less_drawdown.append(name)
        if rows["monthly"]["turnover_rub"] - rows["drift-band"]["turnover_rub"] > 0.01:
            less_turnover.append(name)
        if winners(all_costs["0"]) != winners(all_costs["30"]):
            fee_changes_winner.append(name)
    return {
        "upfront_reduces_drawdown_vs_hold": {"windows": less_drawdown, "target": 4, "met": len(less_drawdown) >= 4},
        "band_reduces_turnover_vs_monthly": {"windows": less_turnover, "target": 4, "met": len(less_turnover) >= 4},
        "fee_changes_winners": {"windows": fee_changes_winner, "target": 1, "met": bool(fee_changes_winner)},
    }


def run(archive_path):
    from history import open_history

    archive = open_history(WINDOWS[-1][2], path=archive_path)
    windows = {}
    for key, start, end in WINDOWS:
        marks, coverage = load_window(archive, start, end)
        inputs = [asdict(m) for m in marks]
        if len(inputs) < 100:
            raise ValueError(f"insufficient common closes in {key}")
        by_cost = {}
        for fee in COSTS_BP:
            rows = {name: replay(marks, name, fee) for name in STRATEGIES}
            hold = rows["hold"]["series"]
            for row in rows.values():
                for point, base in zip(row["series"], hold, strict=True):
                    point["delta_vs_hold_rub"] = point["value_rub"] - base["value_rub"]
            by_cost[str(fee)] = rows
        windows[key] = {"coverage": coverage, "prices_sha256": hashlib.sha256(
            json.dumps(inputs, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest(),
                        "inputs": inputs, "strategies_by_cost_bp": by_cost}
    return {"archive_through": archive["through"], "starting_capital_rub": START_RUB,
            "assets": ["LKOH", "SBMM"], "initial_lkoh_weight": INITIAL, "target_lkoh_weight": TARGET,
            "band_pp": BAND * 100, "scope": "offline price-only close replay; simulated fills",
            "hypothesis_checks": hypothesis_checks(windows), "windows": windows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run(args.archive)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    for name, window in result["windows"].items():
        costs = window["strategies_by_cost_bp"]
        rows = costs["10"]
        print(name, len(window["inputs"]), "; ".join(
            f"{k}: {v['end_rub']:,.0f} RUB, {v['max_drawdown_pct']:.2f}% DD, {v['rebalance_count']} trades"
            for k, v in rows.items()))


if __name__ == "__main__":
    main()
