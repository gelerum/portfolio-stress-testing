"""Prepare paired CSV and graph stimuli plus an interviewer key; do not score people."""

import argparse
import csv
import json
from pathlib import Path

CASES = {"A": ("brent-level-15", "staggered", 0), "B": ("supply-30d-none", "monthly", 35)}
MARKS_PER_CASE = 80


def records(result, scenario, strategy):
    rules = result["matrix"]["events"][scenario]["rules_by_fee"]["10"]["rules"]
    data = []
    for p, h in zip(rules[strategy]["series"], rules["hold"]["series"], strict=True):
        assert p["date"] == h["date"]
        keys = ("value_rub", "oil_value_rub", "fund_value_rub", "cash_rub")
        data.append(dict(zip(("date", "net_rub", "lkoh_rub", "sbmm_rub", "cash_rub"),
                             (p["date"], *(round(p[k] - h[k], 2) for k in keys)), strict=True)))
    return data


def graph(rows):
    # The graphic adds no data; source, units and exact numeric values are in the shared CSV.
    low = min(0, *(v for row in rows for k, v in row.items() if k != "date"))
    high = max(0, *(v for row in rows for k, v in row.items() if k != "date"))

    def y(value):
        return 330 - (value - low) / (high - low or 1) * 280

    html = ['<svg xmlns="http://www.w3.org/2000/svg" width="900" height="390" viewBox="0 0 900 390">',
            '<rect width="900" height="390" fill="white"/>',
            '<text x="60" y="25">Разность к hold, ₽ по закрытиям</text>']
    for i in range(6):
        v = (0 if i == 5 else low + (high - low) * i / 4)
        yy = y(v)
        html += [f'<line x1="72" y1="{yy}" x2="858" y2="{yy}" stroke="#ddd"/>',
                 f'<text x="2" y="{yy+4}" font-size="11">{v:,.0f}</text>']
    for name, color, title in (("net_rub", "#0b132b", "Итого"), ("lkoh_rub", "#b13c24", "LKOH"),
                               ("sbmm_rub", "#136b8c", "SBMM"), ("cash_rub", "#606a12", "Остаток RUB")):
        coords = " ".join(f"{72 + i*786/(len(rows)-1):.2f},{y(row[name]):.2f}" for i, row in enumerate(rows))
        html.append(f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="2"><title>{title}</title></polyline>')
    for i in (0, len(rows)//4, len(rows)//2, 3*len(rows)//4, len(rows)-1):
        x = 72 + i*786/(len(rows)-1)
        html.append(f'<text x="{x}" y="352" text-anchor="middle" font-size="11">{rows[i]["date"]}</text>')
    html.append('<text x="72" y="374" font-size="13"><tspan fill="#0b132b">Итого</tspan> / '
                '<tspan fill="#b13c24">LKOH</tspan> / <tspan fill="#136b8c">SBMM</tspan> / '
                '<tspan fill="#606a12">Остаток RUB</tspan></text></svg>\n')
    return "\n".join(html)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = json.loads(args.input.read_bytes())
    args.output.mkdir(parents=True, exist_ok=True)
    key = {}
    for case, (scenario, rule, start) in CASES.items():
        rows = records(result, scenario, rule)[start:start + MARKS_PER_CASE]
        if len(rows) != MARKS_PER_CASE:
            raise ValueError(f"missing pilot marks for case {case}")
        with (args.output / f"{case}.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=tuple(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        (args.output / f"{case}.svg").write_text(graph(rows), encoding="utf-8")
        worst = min(rows, key=lambda row: row["net_rub"])
        key[case] = {"scenario": scenario, "rule": rule, "worst_vs_hold": worst,
                     "terminal_rub": rows[-1]["net_rub"],
                     "largest_negative_component": min(("lkoh_rub", "sbmm_rub", "cash_rub"), key=worst.get)}
    (args.output / "facilitator-key.json").write_text(json.dumps(key, indent=2)+"\n")


if __name__ == "__main__":
    main()
