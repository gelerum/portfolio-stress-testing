"""Offline replay controls; criteria are frozen in docs/research/replay-iteration-protocol.md."""

import argparse
import hashlib
import json
from datetime import date
from itertools import pairwise
from pathlib import Path
from statistics import median

from rebalance_replay import START_RUB, STRATEGIES, WINDOWS, load_window, replay

COST_BP = 10
EPS_RUB = 0.01


def leaders(results):
    best = max(result["end_rub"] for result in results.values())
    return [s for s in STRATEGIES if best - results[s]["end_rub"] <= EPS_RUB]


def branches(marks):
    return {
        s: replay(marks, s, COST_BP, execution="fixed-quantity") for s in STRATEGIES
    }


def weekday(day):
    return date.fromisoformat(day).weekday() < 5


def shared_drawdown(result, days):
    peak = START_RUB
    worst = 0.0
    rows = [r for r in result["series"] if r["date"] in days]
    if len(rows) != len(days):
        raise ValueError("Missing mark on the shared risk grid")
    for row in rows:
        value = row["value_rub"]
        peak = max(peak, value)
        worst = max(worst, 100 * (1 - value / peak))
    return worst


def weekend_control(marks):
    weekdays = [m for m in marks if weekday(m.day)]
    if len(weekdays) < 2:
        raise ValueError("Need at least two common weekday marks")
    start, end = weekdays[0].day, weekdays[-1].day
    full = [m for m in marks if start <= m.day <= end]
    full_results, weekday_results = branches(full), branches(weekdays)
    days = {m.day for m in weekdays}
    stats = {}
    for s in STRATEGIES:
        base, reduced = full_results[s], weekday_results[s]
        stats[s] = {
            "end_delta_rub": reduced["end_rub"] - base["end_rub"],
            "shared_drawdown_delta_pp": shared_drawdown(reduced, days)
            - shared_drawdown(base, days),
            "native_drawdown_delta_pp": reduced["max_drawdown_pct"]
            - base["max_drawdown_pct"],
            "turnover_delta_rub": reduced["turnover_rub"] - base["turnover_rub"],
        }
    a, b = leaders(full_results), leaders(weekday_results)
    return {
        "start": start,
        "end": end,
        "trimmed_edge_marks": len(marks) - len(full),
        "weekend_marks_removed": len(full) - len(weekdays),
        "full_leaders": a,
        "weekday_leaders": b,
        "strategies": stats,
        "pass": a == b
        and all(
            abs(r["end_delta_rub"]) <= 0.005 * START_RUB
            and abs(r["shared_drawdown_delta_pp"]) <= 0.5
            for r in stats.values()
        ),
    }


def forward_control(sequence):
    rows = []
    for (prior, prior_end, before), (current, _, after) in pairwise(sequence):
        if (
            not before
            or not after
            or not max(m.known_date for m in before) <= prior_end < after[0].day
        ):
            raise ValueError(
                "Previous window must be complete and available before evaluation"
            )
        choice = leaders(branches(before))[0]
        scores = branches(after)
        chosen = scores[choice]
        rows.append(
            {
                "prior": prior,
                "window": current,
                "selected": choice,
                "window_leaders": leaders(scores),
                "delta_end_rub": {
                    s: chosen["end_rub"] - scores[s]["end_rub"]
                    for s in ("hold", "upfront")
                },
                "delta_drawdown_vs_upfront_pp": chosen["max_drawdown_pct"]
                - scores["upfront"]["max_drawdown_pct"],
            }
        )
    stats = {
        s: {
            "wins": sum(r["delta_end_rub"][s] > EPS_RUB for r in rows),
            "median_end_delta_rub": median(r["delta_end_rub"][s] for r in rows),
        }
        for s in ("hold", "upfront")
    }
    risk = median(r["delta_drawdown_vs_upfront_pp"] for r in rows)
    return {
        "rows": rows,
        "baseline_comparison": stats,
        "median_drawdown_vs_upfront_pp": risk,
        "pass": len(rows) == 5
        and risk <= 0.5
        and all(
            v["wins"] >= 3 and v["median_end_delta_rub"] > 0 for v in stats.values()
        ),
    }


def load(raw):
    archive = json.loads(raw)
    return {name: load_window(archive, start, end)[0] for name, start, end in WINDOWS}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    raw = args.archive.read_bytes()
    marks = load(raw)
    windows = {name: weekend_control(grid) for name, grid in marks.items()}
    forward = forward_control(
        [(name, end.isoformat(), marks[name]) for name, _, end in WINDOWS]
    )
    print(
        json.dumps(
            {
                "archive_sha256": hashlib.sha256(raw).hexdigest(),
                "weekends": {
                    "pass": all(r["pass"] for r in windows.values()),
                    "windows": windows,
                },
                "forward": forward,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
