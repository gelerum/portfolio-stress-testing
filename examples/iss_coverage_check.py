"""Compare replay archive marks with board-specific MOEX ISS candles; never write the archive."""

import argparse
import hashlib
import json
import math
import ssl
from datetime import date
from pathlib import Path
from urllib.request import urlopen

from archive_coverage_check import WINDOWS, coverage

START, END = WINDOWS[0][0], WINDOWS[-1][1]
BOARDS = {"LKOH": ("TQBR",), "SBMM": ("TQTF", "TQBR")}


def query(ticker, board):
    return (
        f"https://iss.moex.com/iss/engines/stock/markets/shares/boards/{board}/securities/"
        f"{ticker}/candles.json?from={START}&till={END}&interval=24&iss.meta=off&start="
    )


def candles(load, prefix, *, start=START, end=END):
    sizes, marks, seen = [], {}, set()
    offset = 0
    for _ in range(50):
        page = load(prefix + str(offset))["candles"]
        columns, rows = page["columns"], page["data"]
        if (
            not isinstance(columns, list)
            or not isinstance(rows, list)
            or len(columns) != len(set(columns))
            or not {"begin", "close", "volume"} <= set(columns)
        ):
            raise ValueError("Invalid ISS candle schema")
        sizes.append(len(rows))
        if not rows:
            if not marks:
                raise ValueError(f"ISS returned no usable candles: {prefix}")
            return marks, sizes
        for row in rows:
            values = dict(zip(columns, row, strict=True))
            day = date.fromisoformat(values["begin"][:10]).isoformat()
            close, volume = values["close"], values["volume"]
            if not start <= day <= end or day in seen:
                raise ValueError(f"Unexpected or duplicate ISS candle date: {day}")
            seen.add(day)
            if (
                type(volume) not in (int, float)
                or not math.isfinite(volume)
                or volume < 0
            ):
                raise ValueError(f"Invalid ISS volume: {day}")
            if close is None or volume == 0:
                continue
            if (
                type(close) not in (int, float)
                or not math.isfinite(close)
                or close <= 0
            ):
                raise ValueError(f"Invalid ISS price: {day}")
            marks[day] = close
        offset += len(rows)
    raise ValueError("ISS pagination limit exceeded")


def compare(raw, load):
    archive = json.loads(raw)
    coverage(
        archive
    )  # Reject ambiguous archive definitions rather than silently deduplicating.
    urls, pages, bounds, results = {}, {}, {}, {}
    for ticker, boards in BOARDS.items():
        marks = {}
        for board in boards:
            key = f"{ticker}/{board}"
            urls[key] = query(ticker, board)
            data, pages[key] = candles(load, urls[key])
            if marks.keys() & data.keys():
                raise ValueError(f"Overlapping boards: {key}")
            bounds[key] = [min(data), max(data)]
            marks.update(data)
        local = {
            row[0]: row[1]
            for row in archive["series"][f"moex.close.{ticker}"][0]["observations"]
            if START <= row[0] <= END and row[1] is not None
        }
        results[ticker] = {
            "archive_count": len(local),
            "iss_count": len(marks),
            "only_archive": sorted(local.keys() - marks.keys()),
            "only_iss": sorted(marks.keys() - local.keys()),
            "price_differences_over_0_005_rub": [
                {"date": day, "archive": local[day], "iss_candle": marks[day]}
                for day in sorted(local.keys() & marks.keys())
                if abs(local[day] - marks[day]) > 0.005
            ],
        }
    return {
        "archive_sha256": hashlib.sha256(raw).hexdigest(),
        "range": [START, END],
        "iss_query_prefixes": urls,
        "page_sizes": pages,
        "board_date_bounds": bounds,
        "results": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument(
        "--ca-bundle",
        type=Path,
        help="Optional verified CA bundle, scoped to ISS requests",
    )
    args = parser.parse_args()
    context = ssl.create_default_context(cafile=args.ca_bundle)

    def load(url):
        with urlopen(url, context=context, timeout=15) as response:
            return json.load(response)

    try:
        report = compare(args.archive.read_bytes(), load)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"ISS comparison failed: {error}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
