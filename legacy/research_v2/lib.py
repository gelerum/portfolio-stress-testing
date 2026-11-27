"""Shared helpers for research_v2 experiments: cached data, alignment, OLS.

Everything here is read-only with respect to src/; core modules are imported
and reused, never modified.
"""

import csv
import json
import sys
from bisect import bisect_right
from datetime import date, timedelta
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
SIMULATION = HERE.parents[1] / "services" / "simulation"
sys.path.insert(0, str(SIMULATION / "src"))

DATA = HERE / "data"
RESULTS = HERE / "results"
RESULTS.mkdir(exist_ok=True)
RUN = SIMULATION / "runs" / "2026-11-21_10-46-15"

TICKERS = ["SBER", "T", "NLMK", "SNGS", "GAZP", "SIBN", "LKOH", "TATN",
           "MTSS", "NVTK", "TRNFP", "YDEX", "SBMM"]
SECTOR = {
    "SBER": "банк", "T": "банк", "NLMK": "металлы", "SNGS": "нефть", "GAZP": "газ",
    "SIBN": "нефть", "LKOH": "нефть", "TATN": "нефть", "MTSS": "телеком",
    "NVTK": "газ", "TRNFP": "нефтетранспорт", "YDEX": "IT", "SBMM": "денежный рынок",
}
OIL_NAMES = {"SNGS", "SIBN", "LKOH", "TATN", "GAZP", "NVTK", "TRNFP"}

CALIBRATION_END = date(2026, 2, 24)   # as in the MVP run: data strictly before start
EVENT_START = date(2026, 2, 24)
SHOCK = date(2026, 2, 28)
EVENT_END = date(2026, 3, 10)


def _load(name):
    series = {}
    with open(DATA / name) as handle:
        for row in csv.DictReader(handle):
            series.setdefault(row["ticker"], {})[date.fromisoformat(row["date"])] = float(row["close"])
    return series


def load_all():
    """Return dict name -> {date: close}: tickers, IMOEX, BRENT, USDRUB."""
    out = _load("moex_closes.csv")
    out.update(_load("brent_fred.csv"))
    out.update(_load("usdrub_cbr.csv"))
    return out


def asof(series, day):
    """Last observation on or before `day` (None if absent)."""
    days = sorted(series)
    i = bisect_right(days, day)
    return series[days[i - 1]] if i else None


def run_summary():
    return json.loads((RUN / "run.json").read_text())


def grid(series, days, lag_days=0):
    """Sample `series` as-of each day (optionally shifted back by lag_days)."""
    keys = sorted(series)
    out = []
    for d in days:
        i = bisect_right(keys, d - timedelta(days=lag_days))
        out.append(series[keys[i - 1]] if i else np.nan)
    return np.array(out, dtype=float)


def weekdays(start, end):
    d, out = start, []
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def fridays(start, end):
    return [d for d in weekdays(start, end) if d.weekday() == 4]


def returns(levels):
    return levels[1:] / levels[:-1] - 1


def ols(y, X):
    """OLS with intercept. Returns coef (incl. intercept first), se, r2, resid."""
    mask = np.isfinite(y) & np.all(np.isfinite(X), axis=1)
    y, X = y[mask], X[mask]
    A = np.column_stack([np.ones(len(y)), X])
    coef, *_ = np.linalg.lstsq(A, y, rcond=None)
    resid = y - A @ coef
    dof = max(len(y) - A.shape[1], 1)
    sigma2 = resid @ resid / dof
    cov = sigma2 * np.linalg.inv(A.T @ A)
    r2 = 1 - resid.var() / y.var() if y.var() > 0 else 0.0
    return coef, np.sqrt(np.diag(cov)), r2, resid, cov


def save_json(name, obj):
    path = RESULTS / name
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1, default=str))
    return path


def md_table(headers, rows):
    def fmt(v):
        if isinstance(v, float):
            return f"{v:+.3f}" if abs(v) < 10 else f"{v:,.1f}"
        return str(v)
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(fmt(v) for v in row) + " |" for row in rows]
    return "\n".join(lines)
