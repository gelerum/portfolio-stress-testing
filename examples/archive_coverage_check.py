"""Read-only coverage audit. Observed dates are not a trading calendar."""

import argparse
import hashlib
import json
from datetime import date
from pathlib import Path

TICKERS = ("LKOH", "SBMM")
WINDOWS = tuple(
    (f"{year}-{start}", f"{year}-{end}")
    for year in range(2023, 2027)
    for start, end in (("01-01", "06-30"), ("07-01", "12-31"))
    if (year, start) not in ((2023, "01-01"), (2026, "07-01"))
)


def coverage(archive):
    def weekend(days):
        return sorted(d for d in days if date.fromisoformat(d).weekday() >= 5)

    observed = {}
    for ticker in TICKERS:
        editions = archive["series"][f"moex.close.{ticker}"]
        if len(editions) != 1 or editions[0]["published_at"] is not None:
            raise ValueError(f"{ticker}: expected one non-vintaged series")
        rows = [row for row in editions[0]["observations"] if row[1] is not None]
        days = {row[0] for row in rows}
        if not days or len(days) != len(rows):
            raise ValueError(f"{ticker}: empty or duplicate observations")
        observed[ticker] = days

    windows = []
    for start, end in WINDOWS:
        a, b = [{d for d in observed[t] if start <= d <= end} for t in TICKERS]
        windows.append(
            {
                "start": start,
                "end": end,
                "common": len(a & b),
                "common_weekend": weekend(a & b),
                "only_lkoh": sorted(a - b),
                "only_lkoh_weekend": weekend(a - b),
                "only_sbmm": sorted(b - a),
                "only_sbmm_weekend": weekend(b - a),
            }
        )
    return {
        "scope": "observations only; no session or corporate-action inference",
        "series": {
            t: {
                "count": len(s),
                "first": min(s),
                "last": max(s),
                "weekend": len(weekend(s)),
            }
            for t, s in observed.items()
        },
        "windows": windows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    raw = args.archive.read_bytes()
    print(
        json.dumps(
            {
                "archive_sha256": hashlib.sha256(raw).hexdigest(),
                **coverage(json.loads(raw)),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
