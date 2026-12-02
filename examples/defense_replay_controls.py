"""Two narrow offline accounting/execution sensitivities for the defense."""

import argparse
import json
from datetime import date
from pathlib import Path

from rebalance_replay import (
    INITIAL,
    START_RUB,
    STRATEGIES,
    fill_order,
    fixed_order,
    load_window,
    replay,
)
from replay_iteration import leaders

RECORD = "2025-06-03"
ENTITLEMENT_CLOSE = (
    "2025-06-02"  # T+1 model: the prior eligible close sets entitlement.
)
DIVIDEND_RUB = 541
COST = 10 / 10_000


def dividend_control(marks, per_share=DIVIDEND_RUB):
    by_date = {m.day: m for m in marks}
    if ENTITLEMENT_CLOSE not in by_date or RECORD not in by_date:
        raise ValueError("Missing entitlement or record-date mark")
    base, adjusted = {}, {}
    rows = {}
    for policy in STRATEGIES:
        branch = replay(marks, policy, 10, execution="fixed-quantity")
        base[policy] = branch
        at_close = next(r for r in branch["series"] if r["date"] == ENTITLEMENT_CLOSE)
        shares = at_close["oil_value_rub"] / by_date[ENTITLEMENT_CLOSE].oil
        entitlement = shares * per_share
        peak, dd = START_RUB, 0.0
        for row in branch["series"]:
            value = row["value_rub"] + (entitlement if row["date"] >= RECORD else 0)
            peak = max(peak, value)
            dd = max(dd, 100 * (1 - value / peak))
        adjusted[policy] = {"end_rub": branch["end_rub"] + entitlement}
        rows[policy] = {
            "shares": shares,
            "gross_entitlement_rub": entitlement,
            "price_only_end_rub": branch["end_rub"],
            "with_entitlement_end_rub": adjusted[policy]["end_rub"],
            "price_only_max_drawdown_pct": branch["max_drawdown_pct"],
            "with_entitlement_max_drawdown_pct": dd,
        }
    return {
        "price_only_leaders": leaders(base),
        "with_entitlement_leaders": leaders(adjusted),
        "strategies": rows,
    }


def fixed_delay(signal, scheduled_close, next_open, terminal_close):
    """One sizing decision, two possible fills, then no further orders."""
    values = (START_RUB * INITIAL, START_RUB * (1 - INITIAL))
    qty = tuple(v / p for v, p in zip(values, signal, strict=True))
    order = fixed_order(values, 0.0, signal, 0.6, COST)

    def fill(prices):
        positions, cash, turnover, fees, partial = fill_order(
            order, qty, 0.0, prices, COST
        )
        return {
            "prices": prices,
            "cash_rub": cash,
            "turnover_rub": turnover,
            "fees_rub": fees,
            "partial_fill": partial,
            "end_rub": cash
            + sum(q * p for q, p in zip(positions, terminal_close, strict=True)),
        }

    base, delayed = fill(scheduled_close), fill(next_open)
    return {
        "order_quantity": order,
        "on_close": base,
        "next_open": delayed,
        "delta_end_rub": delayed["end_rub"] - base["end_rub"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("execution_fixture", type=Path)
    args = parser.parse_args()
    marks, _ = load_window(
        json.loads(args.archive.read_bytes()), date(2025, 1, 1), date(2025, 6, 30)
    )
    execution = json.loads(args.execution_fixture.read_bytes())
    result = []
    for case in execution["cases"]:
        dates = [
            case[key]
            for key in ("signal_date", "scheduled_date", "next_date", "terminal_date")
        ]
        if dates != sorted(set(dates)):
            raise ValueError("Expected strictly ordered case dates")
        result.append(
            {
                **case,
                **fixed_delay(
                    case["signal_close"],
                    case["scheduled_close"],
                    [r["open"] for r in case["first_minute"]],
                    case["terminal_close"],
                ),
            }
        )
    print(json.dumps({"dividend": dividend_control(marks), "delay": result}, indent=2))


if __name__ == "__main__":
    main()
