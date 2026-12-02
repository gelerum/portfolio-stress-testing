"""Measure price-definition sensitivity without replacing any archive data."""

import argparse
import hashlib
import json
from dataclasses import replace
from pathlib import Path

from rebalance_replay import COSTS_BP, STRATEGIES, WINDOWS, load_window, replay


def sensitivity(archive, comparison):
    raw = archive.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    document = json.loads(raw)
    if digest != comparison["archive_sha256"]:
        raise ValueError("Comparison refers to a different archive")
    updates = {}
    for ticker, field in [("LKOH", "oil"), ("SBMM", "fund")]:
        rows = comparison["results"][ticker]
        if rows["only_archive"] or rows["only_iss"]:
            raise ValueError("Price-only sensitivity requires identical date sets")
        for row in rows["price_differences_over_0_005_rub"]:
            fields = updates.setdefault(row["date"], {})
            if field in fields:
                raise ValueError("Duplicate price update")
            fields[field] = (row["archive"], row["iss_candle"])
    rows, leaders, checked = [], [], set()
    metrics = ("end_rub", "max_drawdown_pct", "turnover_rub", "rebalance_count")
    for name, start, end in WINDOWS:
        if not any(start.isoformat() <= day <= end.isoformat() for day in updates):
            continue
        marks, _ = load_window(document, start, end)
        alternate = []
        for mark in marks:
            patch = {}
            for field, (original, observed) in updates.get(mark.day, {}).items():
                if getattr(mark, field) != original:
                    raise ValueError(f"Original mark differs on {mark.day}")
                patch[field] = observed
            if patch:
                checked.add(mark.day)
            alternate.append(replace(mark, **patch) if patch else mark)
        for execution in ("target-at-close", "fixed-quantity"):
            for cost in COSTS_BP:
                scores = [{}, {}]
                key = {"window": name, "execution": execution, "cost_bp": cost}
                for strategy in STRATEGIES:
                    before, after = [
                        replay(m, strategy, cost, execution=execution)
                        for m in (marks, alternate)
                    ]
                    for score, branch in zip(scores, (before, after), strict=True):
                        score[strategy] = branch["end_rub"]
                    rows.append(
                        {
                            **key,
                            "strategy": strategy,
                            "delta": {k: after[k] - before[k] for k in metrics},
                            "max_daily_abs_delta_rub": max(
                                abs(a["value_rub"] - b["value_rub"])
                                for a, b in zip(
                                    before["series"], after["series"], strict=True
                                )
                            ),
                        }
                    )
                base, changed = [max(s, key=s.__getitem__) for s in scores]
                leaders.append({**key, "archive": base, "iss": changed})
    if checked != updates.keys():
        raise ValueError("A differing price is not on the common replay grid")
    return {
        "archive_sha256": digest,
        "updates": updates,
        "leaders": leaders,
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("comparison", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            sensitivity(args.archive, json.loads(args.comparison.read_bytes())),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
