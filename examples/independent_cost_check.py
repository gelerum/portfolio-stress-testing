"""Capture public ISS candle pages or replay a saved SBER/GAZP price-only sample."""

import argparse
import hashlib
import json
import ssl
from pathlib import Path
from urllib.request import urlopen

from iss_coverage_check import candles
from rebalance_replay import Mark
from weekend_cost_stress import run_window

START, END = "2026-07-01", "2026-11-30"
TICKERS = ("SBER", "GAZP")


def parse_pages(load):
    quotes, page_sizes = {}, {}
    for ticker in TICKERS:
        prefix = (
            f"https://iss.moex.com/iss/engines/stock/markets/shares/boards/TQBR/securities/"
            f"{ticker}/candles.json?from={START}&till={END}&interval=24&iss.meta=off&start="
        )
        quotes[ticker], page_sizes[ticker] = candles(load, prefix, start=START, end=END)
    left, right = (quotes[t] for t in TICKERS)
    marks = [
        Mark(day, left[day], right[day], day)
        for day in sorted(left.keys() & right.keys())
    ]
    return (
        marks,
        page_sizes,
        {
            "only_sber": sorted(left.keys() - right.keys()),
            "only_gazp": sorted(right.keys() - left.keys()),
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pages", type=Path)
    parser.add_argument(
        "--capture",
        action="store_true",
        help="Fetch over verified HTTPS and write a new source file",
    )
    parser.add_argument("--ca-bundle", type=Path)
    args = parser.parse_args()
    if args.capture:
        entries = {}
        context = ssl.create_default_context(cafile=args.ca_bundle)

        def load(url):
            with urlopen(url, context=context, timeout=15) as response:
                entries[url] = json.load(response)
            return entries[url]

        parse_pages(load)
        with args.pages.open("x") as out:
            json.dump(entries, out, separators=(",", ":"))
            out.write("\n")
        return

    raw = args.pages.read_bytes()
    marks, sizes, gaps = parse_pages(json.loads(raw).__getitem__)
    result = run_window(marks, all_executions=True)
    print(
        json.dumps(
            {
                "source_sha256": hashlib.sha256(raw).hexdigest(),
                "tickers": TICKERS,
                "first": marks[0].day,
                "last": marks[-1].day,
                "page_sizes": sizes,
                **gaps,
                "observed_leader_change": any(
                    not c["same_leaders"] for c in result["cases"]
                ),
                **result,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
