"""Stress scheduled execution costs while preserving the original market marks."""

import argparse
import hashlib
import json
from math import fsum
from pathlib import Path

from rebalance_replay import STRATEGIES, replay
from replay_iteration import COST_BP, leaders, load, weekday

SURCHARGES_BP = (0, 10, 30, 60, 90)
METRICS = ("end_rub", "max_drawdown_pct", "turnover_rub", "fees_rub", "partial_fills")


def run_window(marks, *, all_executions=False):
    weekends = {m.day for m in marks if not weekday(m.day)}
    base, base_leaders = {}, []
    rows = []
    for surcharge in SURCHARGES_BP:
        rate = COST_BP + surcharge if all_executions else COST_BP
        schedule = (
            {} if all_executions else dict.fromkeys(weekends, COST_BP + surcharge)
        )
        results = {
            s: replay(
                marks,
                s,
                rate,
                execution="fixed-quantity",
                execution_costs_bp=schedule,
            )
            for s in STRATEGIES
        }
        winners = leaders(results)
        if surcharge == 0:
            base, base_leaders = results, winners
        rows.append(
            {
                "surcharge_bp": surcharge,
                "leaders": winners,
                "same_leaders": winners == base_leaders,
                **(
                    {"rate_bp": rate, "top_two_gap_rub": top_two_gap(results)}
                    if all_executions
                    else {}
                ),
                "strategies": {
                    s: {
                        **{k: results[s][k] for k in METRICS},
                        "delta": {k: results[s][k] - base[s][k] for k in METRICS},
                        "weekend_turnover_rub": fsum(
                            r["turnover_rub"]
                            for r in results[s]["series"]
                            if r["date"] in weekends
                        ),
                    }
                    for s in STRATEGIES
                },
            }
        )
    return {"marks": len(marks), "weekend_marks": len(weekends), "cases": rows}


def top_two_gap(results):
    first, second = sorted((r["end_rub"] for r in results.values()), reverse=True)[:2]
    return first - second


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument(
        "--all-executions",
        action="store_true",
        help="Apply the surcharge on every execution date",
    )
    args = parser.parse_args()
    raw = args.archive.read_bytes()
    windows = {
        name: run_window(marks, all_executions=args.all_executions)
        for name, marks in load(raw).items()
    }
    stress = [c for w in windows.values() for c in w["cases"] if c["surcharge_bp"]]
    print(
        json.dumps(
            {
                "archive_sha256": hashlib.sha256(raw).hexdigest(),
                "base_bp": COST_BP,
                **({"scope": "all executions"} if args.all_executions else {}),
                "comparisons": len(stress),
                "pass": all(c["same_leaders"] for c in stress),
                "windows": windows,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
