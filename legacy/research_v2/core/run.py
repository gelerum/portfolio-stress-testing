"""Offline run: .venv/bin/python research_v2/core/run.py scenarios/hormuz_mvp.json [--calendar weekday|sessions]"""

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from tsim2.calendar import SessionCalendar, WeekdayCalendar  # noqa: E402
from tsim2.data import Snapshot, moex_close  # noqa: E402
from tsim2.engine import simulate, write  # noqa: E402
from tsim2.scenario import loads, parse  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("scenario")
parser.add_argument("--snapshot", default=str(HERE / "snapshots" / "2026-11-20"))
parser.add_argument("--calendar", choices=["weekday", "sessions"], default="sessions")
args = parser.parse_args()

path = Path(args.scenario) if Path(args.scenario).is_absolute() else HERE / args.scenario
scenario = parse(loads(path.read_text(encoding="utf-8")))
snapshot = Snapshot.load(args.snapshot)
# Backtest: realized sessions stand in for the exchange schedule (published in advance).
# This leaks only the schedule, not prices, and is recorded in run.json -> calendar.known_leak.
calendar = (WeekdayCalendar() if args.calendar == "weekday"
            else SessionCalendar(snapshot.evaluation_view(), [moex_close(t).id for t in scenario.tickers],
                                 source="realized"))
result = simulate(scenario, snapshot, calendar)
out = write(result, HERE / "runs")
for k, v in result.summary.items():
    print(f"{k:30s} {v:,.4f}")
print("output", out.relative_to(HERE.parents[1]))
