"""Offline controls for one self-financing transfer on pinned synthetic price paths."""

import argparse
import hashlib
import json
from copy import deepcopy
from datetime import date
from math import fsum, isfinite
from pathlib import Path
from unittest.mock import patch

from hormuz_decision import MARKS, TICKERS, encoded, prepare
from rebalance_replay import fill_order
from simulation_engine import simulate

CAPITAL = 1_000_000
INITIAL = {"LKOH": 0.45, "TATN": 0.30, "SIBN": 0.25}


def paths():
    spec, closure, refs, snapshot = prepare()
    result = []
    for driver in ({"default": False}, closure):
        branch = deepcopy(spec)
        branch["drivers"]["closure_active"] = driver
        for ticker in TICKERS:
            branch["drivers"][f"quantity_{ticker}"] = {"default": 0}
        result.append(
            [
                (
                    str(row.day),
                    {t: row.values[f"asset_price_{t}"] for t in (*INITIAL, "SBMM")},
                )
                for row in simulate(encoded(branch), snapshot).days
            ]
        )
    if [d for d, _ in result[0]] != [d for d, _ in result[1]]:
        raise ValueError("Mismatched date grids")
    return (
        *result,
        {"snapshot_sha256": hashlib.sha256(snapshot).hexdigest(), "modules": refs},
    )


def scale(base, stress, amplitude, reserve_beta=0):
    return [
        (
            day,
            {
                t: b[t]
                + amplitude
                * (
                    (s[t] - b[t])
                    if t != "SBMM"
                    else reserve_beta * b[t] * (s["LKOH"] / b["LKOH"] - 1)
                )
                for t in b
            },
        )
        for (day, b), (_, s) in zip(base, stress, strict=True)
    ]


def ticket(weight, bp, capital=CAPITAL, starting_marks=MARKS):
    """Size sale so SBMM is exactly weight of after-fee wealth at starting marks."""
    c = bp / 10_000
    k = (1 - c) / (1 + c)
    sale = weight * capital / (k + weight * (1 - k))
    return (-sale / starting_marks["LKOH"], sale * k / starting_marks["SBMM"])


def evaluate(
    path,
    *,
    weight=0.2,
    bp=10,
    at=None,
    lot=None,
    capital=CAPITAL,
    require_both_legs=False,
    starting_marks=MARKS,
):
    tickers = ("LKOH", "SBMM", "TATN", "SIBN")
    if not path or not 0 <= weight <= 0.44 or not 0 <= bp <= 100 or capital <= 0:
        raise ValueError("Invalid domain")
    if lot is not None and lot <= 0:
        raise ValueError("Invalid lot")
    initial = tuple(capital * INITIAL.get(t, 0) / starting_marks[t] for t in tickers)
    order = ticket(weight, bp, capital, starting_marks) + (0, 0)
    if lot:
        order = tuple((1 if q > 0 else -1) * (abs(q) // lot) * lot for q in order)
    quantity, cash, turnover, fee, partial = initial, 0, 0, 0, False
    peaks = [capital, capital]
    mdd = [0.0, 0.0]
    rows = []

    def fill(prices):
        c = bp / 10_000
        if lot:
            # Cap whole-lot buys before fill; never allow fractional cash scaling.
            max_buy = (-order[0]) * prices[0] * (1 - c) / (prices[1] * (1 + c))
            bounded = (order[0], min(order[1], (max_buy // lot) * lot), 0, 0)
            if require_both_legs and (not bounded[0] or not bounded[1]):
                return initial, 0, 0, 0, bool(order[0] or order[1])
            quantities, balance, volume, fees, scaled = fill_order(
                bounded, initial, 0, prices, c
            )
            return quantities, balance, volume, fees, scaled or bounded != order
        return fill_order(order, initial, 0, prices, c)

    if at is None:
        quantity, cash, turnover, fee, partial = fill(
            tuple(starting_marks[t] for t in tickers)
        )
    elif not 0 <= at < len(path):
        raise ValueError("Fill outside path")
    for index, (day, marks) in enumerate(path):
        prices = tuple(marks[t] for t in tickers)
        if any(not isfinite(p) or p <= 0 for p in prices):
            raise ValueError("Invalid prices")
        if index == at:
            quantity, cash, turnover, fee, partial = fill(prices)
        hold, alt = (
            fsum(q * p for q, p in zip(qs, prices, strict=True)) + c
            for qs, c in ((initial, 0), (quantity, cash))
        )
        contrib = {
            t: (q - q0) * p
            for t, q, q0, p in zip(tickers, quantity, initial, prices, strict=True)
        }
        contrib["cash"] = cash
        if abs(fsum(contrib.values()) - (alt - hold)) > 1e-6:
            raise ValueError("Attribution does not reconcile")
        for i, value in enumerate((hold, alt)):
            peaks[i] = max(peaks[i], value)
            mdd[i] = max(mdd[i], 100 * (1 - value / peaks[i]))
        rows.append(
            {
                "date": day,
                "hold": hold,
                "rebalance": alt,
                "delta": alt - hold,
                "contributions": contrib,
                "cash": cash,
                "reserve_pct": 100 * quantity[1] * prices[1] / alt,
            }
        )
    return {
        "end": rows[-1],
        "worst": min(rows, key=lambda x: x["delta"]),
        "mdd_pct": mdd,
        "turnover": turnover,
        "fee": fee,
        "partial": partial,
        "series": rows,
    }


def grid(base, stress):
    out = []
    for amp in (0, 0.25, 0.5, 1, 1.5):
        for bp in (0, 10, 40, 100):
            b = evaluate(base, bp=bp)
            s = evaluate(scale(base, stress, amp), bp=bp)
            out.append(
                {
                    "amp": amp,
                    "bp": bp,
                    "base_end_delta": b["end"]["delta"],
                    "stress_end_delta": s["end"]["delta"],
                    "stress_mdd_pct": s["mdd_pct"],
                    "fee": s["fee"],
                    "worst": s["worst"],
                }
            )
    if any(
        abs(x["stress_end_delta"] - x["base_end_delta"]) > 0.01
        for x in out
        if x["amp"] == 0
    ):
        raise ValueError("Zero-shock control failed")
    return out


def horizon(base, stress):
    b, s = evaluate(base), evaluate(stress)
    return [
        {
            "date": x["date"],
            "base_delta": x["delta"],
            "stress_delta": y["delta"],
            "interaction": y["delta"] - x["delta"],
        }
        for x, y in zip(b["series"], s["series"], strict=True)
    ]


def timing(base, stress):
    del base
    return [
        {
            "at": at,
            **{k: v for k, v in evaluate(stress, at=at).items() if k != "series"},
        }
        for at in (None, 0, 1, len(stress) - 1)
    ]


def reserve(base, stress):
    return [
        {
            "beta": beta,
            "end_delta": r["end"]["delta"],
            "worst_delta": r["worst"]["delta"],
            "mdd_pct": r["mdd_pct"],
        }
        for beta in (-0.25, 0, 0.5, 1, 1.25)
        for r in (evaluate(scale(base, stress, 1, beta)),)
    ]


def sizing(base, stress):
    out = []
    for weight in (0, 0.05, 0.1, 0.2, 0.3, 0.4):
        b, s = evaluate(base, weight=weight), evaluate(stress, weight=weight)
        out.append(
            {
                "weight": weight,
                "base_cost": -b["end"]["delta"],
                "stress_benefit": s["end"]["delta"],
                "worst_delta": s["worst"]["delta"],
                "mdd_relief_pp": s["mdd_pct"][0] - s["mdd_pct"][1],
            }
        )
    return out


def granularity(base, stress):
    del base
    out = []
    for capital in (1_000, 5_000, 25_000, CAPITAL):
        ideal = evaluate(stress, capital=capital, weight=0.05)
        for lot in (1, 10):
            x = evaluate(stress, capital=capital, weight=0.05, lot=lot)
            out.append(
                {
                    "capital": capital,
                    "lot": lot,
                    "turnover": x["turnover"],
                    "cash": x["end"]["cash"],
                    "end_delta": x["end"]["delta"],
                    "continuous_end_delta": ideal["end"]["delta"],
                }
            )
    return out


def paired_execution(base, stress):
    del base
    out = []
    for capital in (5_000, 20_000, 25_000, 50_000, 1_000_000):
        for paired in (False, True):
            x = evaluate(
                stress, capital=capital, weight=0.05, lot=10, require_both_legs=paired
            )
            out.append(
                {
                    "capital": capital,
                    "paired": paired,
                    "turnover": x["turnover"],
                    "cash": x["end"]["cash"],
                    "reserve_pct": x["series"][0]["reserve_pct"],
                    "end_delta": x["end"]["delta"],
                }
            )
    return out


def same_endpoint(base, stress):
    start, end = stress[0][1], stress[-1][1]
    linear = [
        (d, {t: start[t] + i / (len(stress) - 1) * (end[t] - start[t]) for t in end})
        for i, (d, _) in enumerate(stress)
    ]
    out = []
    for name, path in (("engine", stress), ("linear", linear), ("base", base)):
        x = evaluate(path)
        out.append(
            {
                "path": name,
                "end_delta": x["end"]["delta"],
                "worst_delta": x["worst"]["delta"],
                "mdd_pct": x["mdd_pct"],
                "passes_50k_path_limit": x["worst"]["delta"] >= -50_000,
            }
        )
    return out


def historical(archive):
    from history import read_series

    start, end = date(2026, 7, 1), date(2026, 11, 30)
    symbols = (*INITIAL, "SBMM")
    sources = [
        read_series(archive, f"moex.close.{t}", start, end, end) for t in symbols
    ]
    series = [
        {
            r["date"]: r["value"]
            for r in s["observations"]
            if r["available_at"] == r["date"]
        }
        for s in sources
    ]
    common = sorted(set.intersection(*(set(d) for d in series)))
    marks = [
        (day, {t: d[day] for t, d in zip(symbols, series, strict=True)})
        for day in common
    ]
    if len(marks) < 60:
        raise ValueError("Insufficient common marks")
    result = evaluate(marks, starting_marks=marks[0][1])
    return {
        "period": [common[0], common[-1]],
        "marks": len(marks),
        "source_urls": [s["source_url"] for s in sources],
        **{k: v for k, v in result.items() if k != "series"},
    }


def ofz(rates):
    from ofz_curve_decision import run

    with patch.dict("os.environ", {"MARKET_DATA_HISTORY_PATH": str(rates)}):
        data = run(date(2024, 2, 8))
    out = []
    for bp in (0, 10):
        sale, buy = ticket(0.2, bp, starting_marks={"LKOH": 1, "SBMM": 1})
        qty, cash, turnover, fee, _ = fill_order(
            (sale, buy), (CAPITAL, 0), 0, (1, 1), bp / 10_000
        )
        for name, row in data["curve_shift_bp"].items():
            portfolios = row["portfolios"]
            hold_stress = portfolios["hold-10y"]["stress_rub"]
            mult_10y = hold_stress / CAPITAL
            sleeve_2y = portfolios["shorten-to-2y"]["position_contributions_rub"]["2y"]
            mult_2y = 1 + sleeve_2y / (CAPITAL * 0.2)
            delta = fsum((qty[0] * mult_10y, qty[1] * mult_2y, cash, -hold_stress))
            out.append(
                {
                    "scenario": name,
                    "bp": bp,
                    "fee": fee,
                    "turnover": turnover,
                    "base_delta": -fee,
                    "stress_delta": delta,
                    "interaction_delta": delta + fee,
                }
            )
    return {
        k: data[k] for k in ("as_of", "snapshot_sha256", "module", "observations")
    } | {"cases": out}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", type=int, choices=range(1, 11))
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--rates", type=Path)
    args = parser.parse_args()
    if args.step == 9:
        if args.archive is None:
            parser.error("--archive is required for step 9")
        raw = args.archive.read_bytes()
        metadata = {"archive_sha256": hashlib.sha256(raw).hexdigest()}
        result = historical(json.loads(raw))
    elif args.step == 10:
        if args.rates is None:
            parser.error("--rates is required for step 10")
        metadata = {"rates_sha256": hashlib.sha256(args.rates.read_bytes()).hexdigest()}
        result = ofz(args.rates)
    else:
        base, stress, metadata = paths()
        result = (
            grid,
            horizon,
            timing,
            reserve,
            sizing,
            granularity,
            paired_execution,
            same_endpoint,
        )[args.step - 1](base, stress)
    print(
        json.dumps(
            {"step": args.step, **metadata, "result": result}, indent=2, allow_nan=False
        )
    )


if __name__ == "__main__":
    main()
