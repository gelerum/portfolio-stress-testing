"""Fetch the default catalog once and write a hashed offline snapshot.

.venv/bin/python research_v2/core/build_snapshot.py [name]
"""

import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "services" / "simulation" / "src")]

from tsim2.data import Snapshot, default_catalog  # noqa: E402
from tsim2.data.providers import fetch_all  # noqa: E402

TICKERS = ["SBER", "T", "NLMK", "SNGS", "GAZP", "SIBN", "LKOH", "TATN",
           "MTSS", "NVTK", "TRNFP", "YDEX", "SBMM"]
START, END = date(2024, 1, 1), date(2026, 11, 20)

name = sys.argv[1] if len(sys.argv) > 1 else "2026-11-20"
series = fetch_all(default_catalog(TICKERS), START, END)
snap = Snapshot.write(HERE / "snapshots" / name, series,
                      {"range": [START.isoformat(), END.isoformat()], "tool": "build_snapshot.py"})
for sid, entry in snap.manifest["series"].items():
    print(f"{sid:28s} {entry['rows']:5d}  {entry['first']} .. {entry['last']}")
print("digest", snap.digest)
