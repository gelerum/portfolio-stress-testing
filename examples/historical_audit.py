"""Historical readiness audit: exact module fixtures, vintage-only hold paths and separate evaluation."""

import argparse
import csv
import json
import re
from datetime import date
from pathlib import Path
from statistics import linear_regression, mean

from fed_replay.run import alfred_rows, encoded, sha
from historical.compare import DATA, compare
from scenario_runner import LIBRARY, run_suite

from simulation_engine import simulate

REVIEW = DATA.parents[1]
CASE_LIST = [c for c in json.loads((DATA / "scenarios.json").read_bytes()) if c["id"] != "fed-hike-nasdaq100"]
SOURCES = {
    "spot-etf-bitcoin": ("CBBTCUSD", "2024-04-12", "2024-04-10"),
    "boj-hike-usdjpy": ("DEXJPUS", "2024-08-20", "2024-08-14"),
}
WESTMETALL = "https://www.westmetall.com/en/markdaten.php?action=table&field=LME_Ni_cash"
MOF = "https://www.mof.go.jp/jgbs/reference/interest_rate/data/jgbcm_all.csv"


def alfred_url(series, first, last, vintage):
    return (f"https://alfred.stlouisfed.org/graph/alfredgraph.csv?id={series}&cosd={first}"
            f"&coed={last}&vintage_date={vintage}")


def write(path, data):
    path.write_bytes(encoded(data))


def read(path):
    return json.loads(path.read_bytes())


def engine_path(case, anchor, end, *, beta=0, shock=0):
    start = case["event_date"]
    unit = case["unit"]
    fields = {"mark": {"kind": "number", "unit": unit, "minimum": 0},
              "start_mark": {"kind": "number", "unit": unit, "minimum": 0},
              "beta": {"kind": "number", "unit": "1"}, "shock": {"kind": "number", "unit": "1"}}
    spec = {"schema_version": "1", "timeline": {"start": start, "end": end}, "fields": fields,
            "observed": {}, "drivers": {"start_mark": {"default": anchor}, "beta": {"default": beta},
                                        "shock": {"default": shock}},
            "modules": {"research_mark": {"outputs": {"mark": {"op": "multiply", "args": [
                {"op": "current", "name": "start_mark"}, {"op": "add", "args": [
                    {"op": "literal", "value": 1, "unit": "1"}, {"op": "multiply", "args": [
                        {"op": "current", "name": "beta"}, {"op": "current", "name": "shock"}]}]}]}}}}}
    snapshot = {"schema_version": "1", "version": f"audited-anchor:{sha(encoded(anchor))}",
                "cutoff": f"{start}T00:00:00Z", "series": {}}
    result = simulate(encoded(spec), encoded(snapshot))
    return {"prices": {r.day: r.values["mark"] for r in result.days}, "specification": spec, "snapshot": snapshot,
            "specification_sha256": result.specification_sha256, "snapshot_sha256": result.snapshot_sha256}


def jgb(raw, last):
    reader = csv.reader(raw.decode("cp932").splitlines())
    next(reader)
    if next(reader)[2] != "2年":
        raise ValueError("unexpected MOF header")
    offset = {"S": 1925, "H": 1988, "R": 2018}
    rows = {}
    for key, _, value, *_ in reader:
        y, m, d = key[1:].split(".")
        day = date(offset[key[0]] + int(y), int(m), int(d)).isoformat()
        if "2018-01-01" <= day <= last and value != "-":
            rows[day] = float(value) / 100
    return rows


def fit_fx(fx, us, jp):
    from itertools import pairwise

    pairs = [(d, (us[d] - jp[d]) - (us[p] - jp[p]), fx[d] / fx[p] - 1)
             for p, d in pairwise(sorted(fx)) if all(k in series for k in (p, d) for series in (us, jp))]
    if len(pairs) < 250:
        raise ValueError("insufficient common trading dates")
    _, x, y = zip(*pairs, strict=True)
    b, a = linear_regression(x, y)
    ybar = mean(y)
    return {"beta": b, "intercept_not_used": a, "n": len(y), "range": [pairs[0][0], pairs[-1][0]],
            "r2": 1 - sum((vy - (a + b * vx)) ** 2 for vx, vy in zip(x, y, strict=True))
            / sum((v - ybar) ** 2 for v in y)}


def simulate_cases(inputs, output):
    output.mkdir(parents=True, exist_ok=True)
    policies = read(REVIEW / "scenarios/review-policy.json")["modules"]
    results = {}
    for case in CASE_LIST:
        case_id, cutoff = case["id"], case["as_of"]
        row = {"approved_event_path": False, "missing_mechanism": case["missing_mechanism"], "fixture_runs": []}
        for role in case["existing_modules"]:
            for ref in policies[role]:
                version = ref["version"]
                suite = REVIEW / f"scenarios/{role.replace('_', '-')}/v{version}/suite.json"
                row["fixture_runs"].append(run_suite((LIBRARY / f"{role}.v{version}.yaml").read_bytes(), suite))
        if case_id in SOURCES:
            series, _, end = SOURCES[case_id]
            raw = (inputs / f"{series}.pit.csv").read_bytes()
            fx = alfred_rows(raw, series, cutoff, "2018-01-01", cutoff)
            if fx != alfred_rows(raw.rstrip() + f"\n{case['event_date']},999999\n".encode(),
                                 series, cutoff, "2018-01-01", cutoff):
                raise AssertionError("future target value leaked across cutoff")
            anchor_day = max(fx)
            row.update(anchor_day=anchor_day, anchor=fx[anchor_day], catalog_anchor_available=anchor_day == cutoff,
                       target_pit_source=alfred_url(series, "2018-01-01", cutoff, cutoff), target_pit_sha256=sha(raw),
                       hold=engine_path(case, fx[anchor_day], end), future_target_input_ignored=True)
            if case_id == "boj-hike-usdjpy":
                us_raw = (inputs / "DGS2.pit.csv").read_bytes()
                us = alfred_rows(us_raw, "DGS2", cutoff, "2018-01-01", cutoff)
                original = inputs / "jgb.csv"
                if original.exists():
                    jgb_raw = original.read_bytes()
                    jp = jgb(jgb_raw, cutoff)
                    jgb_origin_sha = sha(jgb_raw)
                else:
                    jp = read(inputs / "jgb-2y-through-cutoff.json")
                    frozen = read(inputs / "sealed.json")[case_id]["research_fx"]
                    if sha(encoded(jp)) != frozen["jgb_pre_cutoff_extract_sha256"] or max(jp) > cutoff:
                        raise ValueError("untrusted or out-of-cutoff JGB extract")
                    jgb_origin_sha = frozen["jgb_original_archive_sha256"]
                # Archive is retrospective; only threshold-eligible rows are fed to the fit.
                jp_pinned = encoded(jp)
                (output / "jgb-2y-through-cutoff.json").write_bytes(jp_pinned)
                (output / "DGS2.pit.csv").write_bytes(us_raw)
                fit = fit_fx(fx, us, jp)
                shock = -.0025
                path = engine_path(case, fx[anchor_day], end, beta=fit["beta"], shock=shock)
                if path["prices"] != dict.fromkeys(path["prices"], fx[anchor_day] * (1 + fit["beta"] * shock)):
                    raise AssertionError("conditional FX formula disagrees with Engine")
                row["research_fx"] = {"path": path, "fit": fit, "shock_bp_us_minus_jp": -25,
                                      "jgb_source": MOF, "jgb_original_archive_sha256": jgb_origin_sha,
                                      "jgb_pre_cutoff_extract_sha256": sha(jp_pinned),
                                      "us_source": alfred_url("DGS2", "2018-01-01", cutoff, cutoff),
                                      "us_result_last_day": max(us), "jgb_last_day": max(jp),
                                      "us_vintage_sha256": sha(us_raw), "jgb_vintage_verified": False,
                                      "review_registry_admitted": False}
            (output / f"{series}.pit.csv").write_bytes(raw)
        results[case_id] = row
    write(output / "sealed.json", results)
    (output / "sealed.sha256").write_text(sha((output / "sealed.json").read_bytes()) + "\n")


def nickel_marks(raw):
    text = raw.decode()
    if '<th class="text">date</th><th class="text">LME Nickel Cash-Settlement</th>' not in text:
        raise ValueError("missing exact nickel benchmark column")
    tables = re.findall(r"<td\s*>(\d+\. [A-Za-z]+ \d{4})</td>\s*<td\s*>([\d,.]+)</td>", text)
    names = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
             "November", "December"]
    months = dict(zip(names, range(1, 13), strict=True))
    rows = {}
    for desc, value in tables:
        d, m, y = desc.replace(".", "").split()
        rows[date(int(y), months[m], int(d)).isoformat()] = float(value.replace(",", ""))
    return rows


def nickel(raw, days):
    rows = nickel_marks(raw)
    return {d: rows[d] for d in days}


def evaluate(inputs, output):
    sealed_raw = (output / "sealed.json").read_bytes()
    if sha(sealed_raw) != (output / "sealed.sha256").read_text().strip():
        raise ValueError("simulation archive modified before evaluation")
    sealed = json.loads(sealed_raw)
    catalog = read(DATA / "observations.json")
    results = {}
    for case in CASE_LIST:
        cid = case["id"]
        row, expected = sealed[cid], catalog[cid]
        identity = {key: case[key] for key in ("id", "as_of", "instrument", "unit")}
        sample = dict(expected["prices"])
        fake = {**identity, "prices": dict.fromkeys(sample, 1)}
        # Comparator smoke only: does not establish an independently confirmed price or forecast.
        try:
            cmp = compare(case, expected, fake)
        except ValueError as exc:
            if expected["window"] != "approximate" or "approximate window" not in str(exc):
                raise
            diagnostic = str(exc)
        else:
            if expected["window"] != "dated":
                raise AssertionError("approximate catalog comparator did not fail closed")
            diagnostic = {"catalog_only_return_pct": cmp["checkpoints"][-1]["observed_return_pct"]}
        baseline_end = None
        independent = {}
        series_source = None
        eval_sha = None
        if cid in SOURCES:
            series, vintage, end = SOURCES[cid]
            raw = (inputs / f"{series}.eval.csv").read_bytes()
            (output / f"{series}.eval.csv").write_bytes(raw)
            series_source = alfred_url(series, case["as_of"], end, vintage)
            eval_sha = sha(raw)
            actual = alfred_rows(raw, series, vintage, case["as_of"], end)
            independent = {d: actual[d] for d in sample}
            if row["catalog_anchor_available"]:
                if independent[case["as_of"]] != row["anchor"]:
                    raise ValueError("price vintage mismatch at anchor")
                observed = {"window": "dated", "source": series_source, "prices": list(independent.items())}
                forecast = {**identity, "prices": {case["as_of"]: row["anchor"], **row["hold"]["prices"]}}
                baseline_end = compare(case, observed, forecast)["checkpoints"][-1]["error_percentage_points"]
        if cid == "indonesia-nickel-quota":
            archived = inputs / "westmetall.html.txt"
            raw = (archived if archived.exists() else inputs / "ni.html").read_bytes()
            (output / "westmetall.html.txt").write_bytes(raw)
            independent = nickel(raw, sample)
            series_source = WESTMETALL
            eval_sha = sha(raw)
        comparisons = [{"day": day, "catalog": value, "source": independent[day]}
                       for day, value in sample.items() if day in independent]
        metrics = None
        if cid == "boj-hike-usdjpy":
            start = row["anchor"]
            metrics = {day: {"actual": value, "hold": start, "stress": row["research_fx"]["path"]["prices"][day],
                             "observed_return_from_older_anchor_pct": 100 * (value / start - 1)}
                       for day, value in independent.items() if day in row["hold"]["prices"]}
        results[cid] = {"catalog_check": diagnostic, "independent_checkpoints": comparisons,
                        "actual_external_source": series_source, "actual_source_sha256": eval_sha,
                        "hold_final_error_pp": baseline_end, "fx_research_older_anchor": metrics,
                        "approved_event_path": row["approved_event_path"]}
    write(output / "evaluation.json", results)
    print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("stage", choices=("simulate", "evaluate"))
    cli.add_argument("inputs", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    (simulate_cases if args.stage == "simulate" else evaluate)(args.inputs, args.output)
