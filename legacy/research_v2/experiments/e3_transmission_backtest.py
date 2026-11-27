"""E3. Out-of-sample test of the oil→equity transmission on the 2026 Hormuz event.

The ACTUAL Brent path is fed in, so only the transmission block is evaluated.
Prediction for ticker i over a window: r_i = beta_i * Brent_return (no drift).

Specs (all use information available before 2026-02-24):
  zero      r_i = 0 (naive benchmark)
  mvp       daily OLS betas from the archived MVP run
  weekly    weekly OLS betas 2024-01..2026-02 (E2)
  analogue  pooled event betas from past geopolitical supply shocks
            (Abqaiq 2019, Iran-Israel Oct 2024, Israel-Iran Jun 2025 up & ceasefire down)
  prior     transparent sector prior (oil 0.35, gas 0.20, other 0)
Ex-post reference (NOT a forecast): crisis-regime weekly betas Feb-Jun 2026.
"""

import csv
import json
import sys
from datetime import date
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import (DATA, RESULTS, SECTOR, TICKERS, asof, fridays, grid, load_all,  # noqa: E402
                 md_table, ols, returns, run_summary, save_json)

S = load_all()
E19 = {}
for row in csv.DictReader(open(DATA / "events_2019.csv")):
    E19.setdefault(row["ticker"], {})[date.fromisoformat(row["date"])] = float(row["close"])

EVENTS = [  # (name, source, t0, t1)
    ("Abqaiq 2019", E19, date(2019, 9, 13), date(2019, 9, 16)),
    ("Iran→Israel Oct-2024", S, date(2024, 9, 30), date(2024, 10, 7)),
    ("Israel→Iran Jun-2025", S, date(2025, 6, 12), date(2025, 6, 19)),
    ("Ceasefire Jun-2025", S, date(2025, 6, 19), date(2025, 6, 24)),
]


def window_ret(series, t0, t1):
    a, b = asof(series, t0), asof(series, t1)
    return None if a is None or b is None else b / a - 1


# ---- analogue event betas (OLS through origin across events) -------------
event_rows, analogue, loo = [], {}, {}
for name, src, t0, t1 in EVENTS:
    event_rows.append((name, f"{t0}→{t1}", window_ret(src["BRENT"], t0, t1) * 100,
                       (window_ret(src["IMOEX"], t0, t1) or 0) * 100))
for t in TICKERS:
    pairs = []
    for name, src, t0, t1 in EVENTS:
        if t in src:
            y, x = window_ret(src[t], t0, t1), window_ret(src["BRENT"], t0, t1)
            if y is not None:
                pairs.append((name, x, y))
    if not pairs:
        analogue[t] = 0.0
        continue
    xs, ys = np.array([p[1] for p in pairs]), np.array([p[2] for p in pairs])
    analogue[t] = float(xs @ ys / (xs @ xs))
    loo[t] = [float(np.delete(xs, k) @ np.delete(ys, k) / (np.delete(xs, k) @ np.delete(xs, k)))
              for k in range(len(xs))] if len(xs) > 1 else [analogue[t]]

e2 = json.loads((RESULTS / "e2_betas.json").read_text())["tickers"]
mvp = {t: v["beta_oil"] for t, v in run_summary()["calibration"].items()}
prior = {t: {"нефть": 0.35, "газ": 0.20}.get(SECTOR[t], 0.0) for t in TICKERS}
specs = {"zero": dict.fromkeys(TICKERS, 0.0), "mvp": mvp,
         "weekly": {t: e2[t]["w"] for t in TICKERS}, "analogue": analogue, "prior": prior}

# ---- ex-post crisis regime -------------------------------------------------
wd = fridays(date(2026, 2, 20), date(2026, 6, 26))
bw = returns(grid(S["BRENT"], wd))
crisis = {t: ols(returns(grid(S[t], wd)), bw[:, None])[0][1] for t in TICKERS}

# ---- evaluation windows ----------------------------------------------------
T0 = date(2026, 2, 24)
WINDOWS = [date(2026, 3, 10), date(2026, 4, 2), date(2026, 5, 29)]
weights = {t: asof(S[t], T0) for t in TICKERS}   # 1 share each, as in main.py
wsum = sum(weights.values())
results, table = {}, []
for t1 in WINDOWS:
    oil = window_ret(S["BRENT"], T0, t1)
    act = {t: window_ret(S[t], T0, t1) for t in TICKERS}
    port_act = sum(weights[t] * act[t] for t in TICKERS) / wsum
    for name, beta in specs.items():
        pred = {t: beta[t] * oil for t in TICKERS}
        err = np.array([pred[t] - act[t] for t in TICKERS])
        port_pred = sum(weights[t] * pred[t] for t in TICKERS) / wsum
        hits = sum(np.sign(pred[t]) == np.sign(act[t]) for t in TICKERS if abs(pred[t]) > 1e-9)
        nz = sum(abs(pred[t]) > 1e-9 for t in TICKERS)
        oil_names = [t for t in TICKERS if SECTOR[t] in {"нефть", "газ"}]
        mae_oil = float(np.mean([abs(pred[t] - act[t]) for t in oil_names]))
        results[f"{t1}:{name}"] = dict(brent=oil, mae=float(np.mean(abs(err))), mae_oil=mae_oil,
                                       port_pred=port_pred, port_act=port_act, hits=f"{hits}/{nz}")
        table.append((str(t1), f"{oil*100:+.0f}%", name, np.mean(abs(err)) * 100, mae_oil * 100,
                      port_pred * 100, port_act * 100, f"{hits}/{nz}"))

save_json("e3_transmission.json", dict(analogue=analogue, loo=loo, crisis_expost=crisis,
                                       results=results, specs=specs))
print("E3. Аналоговые события")
print(md_table(["событие", "окно", "Brent %", "IMOEX %"], event_rows))
print("\nБеты по спецификациям (+ ex-post кризисный режим Feb–Jun 2026, недельные)")
print(md_table(["тикер", "MVP", "weekly", "analogue", "LOO min..max", "prior", "crisis ex-post"],
               [(t, mvp[t], e2[t]["w"], analogue[t],
                 f"{min(loo.get(t, [0])):+.2f}..{max(loo.get(t, [0])):+.2f}", prior[t], crisis[t])
                for t in TICKERS]))
print("\nOOS-ошибка передачи (фактический Brent на входе), старт 24.02.2026")
print(md_table(["конец", "Brent", "спецификация", "MAE все, п.п.", "MAE нефтегаз, п.п.",
                "портфель прогноз %", "портфель факт %", "знак"], table))
