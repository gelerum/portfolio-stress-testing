"""Cache public market data for offline research (no secrets are written).

Sources:
- 13 portfolio tickers + IMOEX: T-Invest GetCandles via the project's InvestData
  (token is read by InvestData from .env and never stored here);
- Brent spot: FRED DCOILBRENTEU (same source the MVP fell back to);
- USD/RUB: Bank of Russia official rate (cbr.ru XML_dynamic, R01235).

Run once from the repo root:  .venv/bin/python research_v2/fetch_data.py
"""

import csv
import io
import re
import sys
from datetime import date
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "simulation" / "src"))

from t_simulation.data import InvestData  # noqa: E402

OUT = Path(__file__).parent / "data"
START, END = date(2024, 1, 1), date(2026, 11, 20)
TICKERS = ["SBER", "T", "NLMK", "SNGS", "GAZP", "SIBN", "LKOH", "TATN",
           "MTSS", "NVTK", "TRNFP", "YDEX", "SBMM"]


def write(name, rows):
    with open(OUT / name, "w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["date", "ticker", "close"])
        writer.writerows(rows)
    print(f"{name}: {len(rows)} rows")


def imoex_uid(invest):
    for item in invest.call("InstrumentsService/Indicatives", {})["instruments"]:
        if item.get("ticker") == "IMOEX":
            return item["uid"]
    raise ValueError("IMOEX indicative not found")


def main():
    OUT.mkdir(exist_ok=True)
    invest = InvestData()
    rows = []
    for ticker in TICKERS:
        for day, close in sorted(invest.closes(invest.instrument(ticker), START, END).items()):
            rows.append((day.isoformat(), ticker, close))
    for day, close in sorted(invest.closes(imoex_uid(invest), START, END).items()):
        rows.append((day.isoformat(), "IMOEX", close))
    write("moex_closes.csv", rows)

    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id=DCOILBRENTEU&cosd={START}&coed={END}"
    with urlopen(url, timeout=30) as response:
        reader = csv.DictReader(io.TextIOWrapper(response, encoding="utf-8"))
        brent = [(r["observation_date"], "BRENT", float(r["DCOILBRENTEU"]))
                 for r in reader if r["DCOILBRENTEU"] not in {"", "."}]
    write("brent_fred.csv", brent)

    url = ("https://www.cbr.ru/scripts/XML_dynamic.asp?"
           f"date_req1={START:%d/%m/%Y}&date_req2={END:%d/%m/%Y}&VAL_NM_RQ=R01235")
    with urlopen(url, timeout=30) as response:
        text = response.read().decode("windows-1251")
    fx = [(f"{y}-{m}-{d}", "USDRUB", float(v.replace(",", ".")))
          for d, m, y, v in re.findall(
              r'Record Date="(\d\d)\.(\d\d)\.(\d{4})".*?<Value>([\d,]+)</Value>', text)]
    write("usdrub_cbr.csv", fx)


if __name__ == "__main__":
    main()
