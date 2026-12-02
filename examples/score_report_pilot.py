"""Score paired report usability attempts graded by a moderator (no personal data)."""

import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from statistics import median

FIELDS = ("participant", "case", "format", "position", "seconds", "timeout", "a", "b", "c", "d")
ORDERS = {
    (("A", "graph"), ("B", "table")): "A-graph-first",
    (("A", "table"), ("B", "graph")): "A-table-first",
    (("B", "graph"), ("A", "table")): "B-graph-first",
    (("B", "table"), ("A", "graph")): "B-table-first",
}


def summarize(rows):
    pairs = {}
    for row in rows:
        if set(row) != set(FIELDS) or any(row[key] is None for key in FIELDS):
            raise ValueError("unexpected or incomplete record fields")
        pid = row["participant"]
        if len(pid) != 3 or pid[0] != "P" or not pid[1:].isascii() or not pid[1:].isdigit():
            raise ValueError("use anonymous IDs P01, P02, …")
        if row["position"] not in {"1", "2"} or any(row[k] not in {"0", "1"} for k in FIELDS[5:]):
            raise ValueError("invalid attempt position or flag")
        seconds = float(row["seconds"])
        timeout = row["timeout"] == "1"
        if not (0 < seconds <= 240 and (not timeout or seconds == 240)):
            raise ValueError("invalid attempt timing")
        position = int(row["position"])
        pair = pairs.setdefault(pid, {})
        if position in pair:
            raise ValueError("duplicate attempt")
        pair[position] = (row["case"], row["format"], seconds, timeout, *(row[k] == "1" for k in "abcd"))

    if not 8 <= len(pairs) <= 12:
        raise ValueError("the protocol requires 8–12 complete pairs")

    by_format = {"graph": [], "table": []}
    by_case = {(case, fmt): [] for case in "AB" for fmt in by_format}
    by_order = {key: [] for key in ORDERS.values()}
    for pair in pairs.values():
        order_key = tuple(pair[i][:2] for i in sorted(pair))
        if order_key not in ORDERS:
            raise ValueError("each participant must follow one of the four paired orders")
        for attempt in pair.values():
            case, fmt = attempt[:2]
            by_format[fmt].append(attempt)
            by_case[case, fmt].append(attempt)
            by_order[ORDERS[order_key]].append(attempt)

    def aggregate(attempts):
        times = [value[2] for value in attempts if not value[3] and all(value[4:])]
        return {
            "attempts": len(attempts),
            "all_correct": len(times),
            "median_correct_seconds": median(times) if times else None,
            "timeouts": sum(value[3] for value in attempts),
            "interpretation_errors_non_timeout": sum(not value[3] and not value[-1] for value in attempts),
            "correct_by_question_non_timeout": {
                k: sum(not x[3] and x[i] for x in attempts) for i, k in enumerate("abcd", start=4)
            },
        }

    results = {fmt: aggregate(attempts) for fmt, attempts in by_format.items()}
    counts = Counter({k: len(v) // 2 for k, v in by_order.items()})
    balanced = max(counts.values()) - min(counts.values()) <= 1
    graph, table = (results[k] for k in ("graph", "table"))
    g, t = graph["median_correct_seconds"], table["median_correct_seconds"]
    return {
        "participants": len(pairs),
        "order_counts": dict(counts),
        "balanced_orders": balanced,
        "by_format": results,
        "by_case_and_format": {f"{case}-{fmt}": aggregate(v) for (case, fmt), v in by_case.items()},
        "by_order_and_format": {
            order: {fmt: aggregate([v for v in rows if v[1] == fmt]) for fmt in by_format}
            for order, rows in by_order.items()
        },
        "median_ratio": g / t if g is not None and t is not None else None,
        "pilot_criterion_met": None if g is None or t is None or not balanced else (
            g <= 0.8 * t and graph["all_correct"] >= table["all_correct"] - 1
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", type=Path)
    source.add_argument("--blank", action="store_true", help="print a blank CSV header")
    args = parser.parse_args()
    if args.blank:
        print(",".join(FIELDS))
        return
    with args.input.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != FIELDS:
            parser.error("unexpected CSV header; use --blank")
        print(json.dumps(summarize(reader), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
