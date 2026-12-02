"""Run the offline executable portions of research experiments 1–3."""

import argparse
import json
from datetime import date, timedelta
from itertools import pairwise
from math import exp, fsum, log
from pathlib import Path

import numpy as np
from rebalance_replay import COSTS_BP, STRATEGIES, WINDOWS, Mark, load_window, replay

EVENTS = {
    "red-sea": "2023-12-15", "boj": "2024-07-31", "deepseek": "2025-01-27",
    "rare-earths": "2025-04-04", "nickel": "2026-02-11",
}
CHECKPOINTS = (1, 5, 10)
MATRIX_START = date(2026, 2, 16)
MATRIX_END = date(2026, 6, 30)
EPS = 1e-8


def compact(report):
    report = report.copy()
    points = report.pop("series")
    report["max_weight_error_pp"] = max((100 * abs(row["oil_weight"] - row["target_oil_weight"])
                                        for row in points if row["target_oil_weight"] is not None), default=0.0)
    return report


def winners(rows):
    best = max(row["end_rub"] for row in rows.values())
    return sorted(key for key, row in rows.items() if best - row["end_rub"] <= 0.01)


def execution_control(archive):
    results = {}
    for key, first, last in WINDOWS:
        marks, coverage = load_window(archive, first, last)
        models = {model: {str(fee): {name: compact(replay(marks, name, fee, execution=model))
                                    for name in STRATEGIES} for fee in COSTS_BP}
                  for model in ("target-at-close", "fixed-quantity")}
        comparison = {mode: winners(rows["10"]) for mode, rows in models.items()}
        results[key] = {"closes": len(marks), "coverage": coverage, "models": models, "winners_10bp": comparison,
                        "winner_changed": comparison["target-at-close"] != comparison["fixed-quantity"]}
    return results


def eligible_mark(rows, day):
    cutoff = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    valid = ((d, avail, v) for d, v, avail, until in rows
             if d <= cutoff and avail <= cutoff and (until is None or cutoff <= until) and v is not None and v > 0)
    match = max(valid, default=None)
    if match is None or (date.fromisoformat(day) - date.fromisoformat(match[0])).days > 10:
        return None
    return match[2]


def observations(archive):
    from history import read_series

    dates = date(2022, 1, 1), date.fromisoformat(archive["through"])
    asset = read_series(archive, "moex.close.LKOH", dates[0], dates[1], dates[1])["observations"]
    asset = sorted(asset, key=lambda a: a["date"])
    cols = [archive["series"][key][0]["observations"] for key in ("fred.brent_spot", "cbr.usd_rub")]
    marks = {r["date"]: tuple(eligible_mark(series, r["date"]) for series in cols) for r in asset}
    changes = {}
    for prev, today in pairwise(asset):
        d = today["date"]
        a, b = marks[prev["date"]], marks[d]
        if any(v is None for v in (*a, *b)):
            continue
        changes[d] = {"x": tuple(log(v / u) for u, v in zip(a, b, strict=True)),
                      "y": log(today["value"] / prev["value"]),
                      "last_available": max(prev["available_at"], today["available_at"])}
    return [row["date"] for row in asset], changes


def fit(changes, as_of, exclude=()):
    # Use a common complete-case training set, never labels unavailable at the forecast origin.
    train = [row for day, row in changes.items() if day < as_of and row["last_available"] < as_of
             and day not in exclude]
    if len(train) < 120:
        raise ValueError(f"only {len(train)} eligible paired daily training rows at {as_of}")
    x = np.asarray([[1, *row["x"]] for row in train]); y = np.asarray([row["y"] for row in train])
    coefficients = {}
    for key, k in (("brent", 2), ("brent-fx", 3)):
        beta, _, rank, _ = np.linalg.lstsq(x[:, :k], y, rcond=None)
        if rank != k:
            raise ValueError(f"singular factor design: {key}")
        coefficients[key] = beta.tolist()
    return coefficients, len(train)


def cumulative(values):
    return 100 * (exp(fsum(values)) - 1)


def factor_control(days, changes):
    sets = {key: [d for d in days if d >= start][:10] for key, start in EVENTS.items()}
    excluded = set().union(*sets.values())
    outcomes = {}
    for key, event in sets.items():
        if len(event) != 10 or any(d not in changes for d in event):
            outcomes[key] = {"blocked": "missing paired returns on the exact ten-session window"}
            continue
        beta, n = fit(changes, EVENTS[key], excluded)
        actual = [changes[d]["y"] for d in event]
        result = {"days": event, "train_rows": n, "coefficients": beta, "points": []}
        for k in CHECKPOINTS:
            row = {"session": k, "actual_pct": cumulative(actual[:k]), "frozen": 0.0}
            for model, weights in beta.items():
                row[model] = cumulative(fsum(a*b for a, b in zip(weights, (1, *changes[d]["x"]))) for d in event[:k])
            result["points"].append(row)
        outcomes[key] = result
    points = [row for event in outcomes.values() for row in event.get("points", [])]
    def sign(x):
        return (x > EPS) - (x < -EPS)

    metrics = {m: {"mae_pp": fsum(abs(row[m] - row["actual_pct"]) for row in points)/len(points),
                   "correct_sign": sum(sign(row[m]) == sign(row["actual_pct"]) for row in points)}
               for m in ("frozen", "brent", "brent-fx")} if points else {}
    eligible = (len(points) == len(EVENTS)*len(CHECKPOINTS) and
                metrics["brent-fx"]["mae_pp"] <= 0.9*metrics["brent"]["mae_pp"] and
                metrics["brent-fx"]["correct_sign"] >= metrics["brent"]["correct_sign"])
    return {"episodes": outcomes, "points_evaluated": len(points), "metrics": metrics, "fx_gate": eligible}


def pareto(rows):
    return sorted(a for a, p in rows.items() if not any(
        q["end_rub"] >= p["end_rub"] - 0.01 and q["max_drawdown_pct"] <= p["max_drawdown_pct"] + 1e-6 and
        (q["end_rub"] > p["end_rub"] + 0.01 or q["max_drawdown_pct"] < p["max_drawdown_pct"] - 1e-6)
        for b, q in rows.items() if a != b))


def event_matrix(archive, changes, fx_ready):
    marks, coverage = load_window(archive, MATRIX_START, MATRIX_END)
    if len(marks) < 45:
        raise ValueError("under 45 common closes")
    betas, n = fit(changes, marks[0].day)
    onset = date.fromisoformat(marks[8].day)
    scenarios = {"control": (1, 0, False, 0), "brent-level-15": (1.15, 5, True, 0),
                 **{f"supply-{d}d-{tag}": (1/ratio, d, False, 0) for d in (7, 30)
                    for tag, ratio in (("none", 0.8), ("half", 0.9))}}
    if fx_ready:
        scenarios["fx-10"] = (1, 5, True, 0.10)
    blocked = {"ofz-multiday": "no validated multi-day prices/execution model for two maturities"}
    if not fx_ready:
        blocked["fx-10"] = "FX channel did not meet the predeclared factor gate"
    results = {}
    bases = {fee: {s: replay(marks, s, fee, execution="fixed-quantity") for s in STRATEGIES} for fee in COSTS_BP}
    for event, (level, length, sessions, fx) in scenarios.items():
        weights = betas["brent-fx"] if fx else betas["brent"]
        multiplier = exp(weights[1]*log(level) + (weights[2]*log(1 + fx) if fx else 0))
        stress = [Mark(p.day, p.oil * multiplier, p.fund, p.known_date) if i >= 8 and
                  (i - 8 < length if sessions else date.fromisoformat(p.day) < onset + timedelta(days=length))
                  else p for i, p in enumerate(marks)]
        by_fee = {}
        for fee, base in bases.items():
            rows = {s: replay(stress, s, fee, execution="fixed-quantity") for s in STRATEGIES}
            for s, row in rows.items():
                points = row["series"]
                for p, b, h in zip(points, base[s]["series"], rows["hold"]["series"], strict=True):
                    p["stress_minus_base_rub"] = p["value_rub"] - b["value_rub"]
                    p["stress_minus_hold_rub"] = p["value_rub"] - h["value_rub"]
                worst = min(points, key=lambda p: p["stress_minus_hold_rub"])
                row["worst_vs_hold"] = {"date": worst["date"], "rub": worst["stress_minus_hold_rub"]}
            if event == "control":
                assert all(p["stress_minus_base_rub"] == 0 for row in rows.values() for p in row["series"])
            by_fee[str(fee)] = {"pareto": pareto(rows), "rules": rows}
        results[event] = {"shock_multiplier_on_lkoh": multiplier, "rules_by_fee": by_fee}
    across = [set(row["rules_by_fee"]["10"]["pareto"]) for k, row in results.items() if k != "control"]
    return {"status": "partial" if blocked else "completed", "blocked": blocked, "sessions": len(marks),
            "first": marks[0].day, "last": marks[-1].day, "shock_start": onset.isoformat(), "coverage": coverage,
            "train_rows": n, "coefficients": betas, "common_pareto_10bp": sorted(set.intersection(*across)),
            "scope": "offline conditional overlays on a realized price path; not a forecast or service run",
            "events": results}


def main():
    from history import open_history

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    archive = open_history(WINDOWS[-1][2], path=args.archive)
    days, changes = observations(archive)
    factors = factor_control(days, changes)
    results = {"execution": execution_control(archive), "factors": factors,
               "matrix": event_matrix(archive, changes, factors["fx_gate"])}
    args.output.write_text(json.dumps(results, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
