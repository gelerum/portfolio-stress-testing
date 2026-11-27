"""E1. Where does the MVP miss on the real Feb-Mar 2026 event?

Splits the error into: (a) oil block (modeled vs actual Brent) and
(b) transmission block (beta to Brent) using the archived MVP run.
"""

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import RUN, SECTOR, md_table, run_summary, save_json  # noqa: E402

run = run_summary()
cal = run["calibration"]
rows = list(csv.DictReader(open(RUN / "positions.csv")))
daily = list(csv.DictReader(open(RUN / "daily.csv")))

start = {r["ticker"]: float(r["price_rub"]) for r in rows if r["date"] == "2026-02-24" and r["branch"] == "base"}
last = "2026-03-10"
model = {(r["branch"], r["ticker"]): float(r["price_rub"]) for r in rows if r["date"] == last}
# actual: last available quote on or before the end date
actual = {}
for r in rows:
    if r["branch"] == "base" and r["actual_price_rub"]:
        actual[r["ticker"]] = float(r["actual_price_rub"])

stress_brent = [float(d["brent_usd"]) for d in daily if d["branch"] == "stress"]
actual_brent = [float(d["actual_brent_usd"]) for d in daily if d["branch"] == "stress" and d["actual_brent_usd"]]
base_brent = run["base_brent_usd"]
model_oil = stress_brent[-1] / base_brent - 1
real_oil = actual_brent[-1] / base_brent - 1

table, out = [], []
for t, p0 in start.items():
    r_act = actual[t] / p0 - 1
    r_base = model[("base", t)] / p0 - 1
    r_stress = model[("stress", t)] / p0 - 1
    beta = cal[t]["beta_oil"]
    need = (r_act - r_base) / real_oil
    out.append(dict(ticker=t, sector=SECTOR[t], actual=r_act, base=r_base, stress=r_stress,
                    beta_mvp=beta, oil_effect_model_brent=beta * model_oil,
                    oil_effect_actual_brent=beta * real_oil, implied_beta=need))
    table.append((t, SECTOR[t], r_act * 100, r_stress * 100, (r_stress - r_base) * 100,
                  beta, need))

port0 = sum(start.values())
port_act = sum(actual.values()) / port0 - 1
port_stress = sum(model[("stress", t)] for t in start) / port0 - 1
port_base = sum(model[("base", t)] for t in start) / port0 - 1
oil_weight = sum(start[t] for t in start if SECTOR[t] in {"нефть", "газ", "нефтетранспорт"}) / port0

summary = dict(
    brent_model_end=stress_brent[-1], brent_actual_end=actual_brent[-1],
    brent_model_ret=model_oil, brent_actual_ret=real_oil,
    portfolio_actual=port_act, portfolio_stress=port_stress, portfolio_base=port_base,
    oil_and_gas_weight=oil_weight,
    oil_block_error_pp=(model_oil - real_oil) * 100,
    mae_ticker_pp=sum(abs(o["actual"] - o["stress"]) for o in out) / len(out) * 100,
    sign_hits=sum((o["actual"] - o["base"]) * (o["stress"] - o["base"]) > 0 for o in out),
)
save_json("e1_mvp_error.json", {"summary": summary, "tickers": out})

print("E1. MVP vs факт, 24.02 → 10.03.2026 (цены — архив прогона)")
print(md_table(["тикер", "сектор", "факт %", "модель stress %", "stress−base п.п.", "β MVP", "β нужная"], table))
print()
for k, v in summary.items():
    print(f"{k:28s} {v:+.4f}" if isinstance(v, float) else f"{k:28s} {v}")
