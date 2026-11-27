"""Cache extra history for analogue supply-shock events outside 2024+ (Abqaiq, Sep 2019).

.venv/bin/python research_v2/fetch_events.py
"""

import csv
import io
import sys
from datetime import date
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "simulation" / "src"))
from t_simulation.data import InvestData  # noqa: E402

OUT = Path(__file__).parent / "data" / "events_2019.csv"
START, END = date(2019, 8, 15), date(2019, 10, 15)
TICKERS = ["SBER", "NLMK", "SNGS", "GAZP", "SIBN", "LKOH", "TATN", "MTSS", "NVTK", "TRNFP", "YDEX"]

invest = InvestData()
rows = []
for t in TICKERS:
    rows += [(d.isoformat(), t, v) for d, v in sorted(invest.closes(invest.instrument(t), START, END).items())]
for item in invest.call("InstrumentsService/Indicatives", {})["instruments"]:
    if item.get("ticker") == "IMOEX":
        rows += [(d.isoformat(), "IMOEX", v) for d, v in sorted(invest.closes(item["uid"], START, END).items())]
url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id=DCOILBRENTEU&cosd={START}&coed={END}"
with urlopen(url, timeout=30) as response:
    for r in csv.DictReader(io.TextIOWrapper(response, encoding="utf-8")):
        if r["DCOILBRENTEU"] not in {"", "."}:
            rows.append((r["observation_date"], "BRENT", float(r["DCOILBRENTEU"])))
with open(OUT, "w", newline="") as handle:
    writer = csv.writer(handle)
    writer.writerow(["date", "ticker", "close"])
    writer.writerows(rows)
print(OUT.name, len(rows))
