"""Run the frozen Fed pilot with the real Engine; evaluate in a separate invocation."""

import argparse
import csv
import gzip
import hashlib
import io
import json
import math
from datetime import date
from itertools import pairwise
from pathlib import Path
from statistics import linear_regression, mean, stdev

from simulation_engine import SimulationError, simulate
from simulation_engine.documents import read_module

HERE = Path(__file__).resolve().parent
CASE_ID = "fed-hike-nasdaq100"
ROLE = "index_yield_response"
FIELD = "stressed_index_points"


def encoded(doc):
    return (json.dumps(doc, sort_keys=True, indent=2, allow_nan=False, ensure_ascii=False) + "\n").encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def alfred_rows(raw, series, vintage, first, last):
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")))
    if next(reader, None) != ["observation_date", f"{series}_{vintage.replace('-', '')}"]:
        raise ValueError(f"missing exact ALFRED vintage header for {series} on {vintage}")
    rows = {}
    for entry in reader:
        day, value = entry
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("noncanonical ALFRED date")
        if not first <= day <= last or value in {"", "."}:
            continue
        number = float(value)
        if day in rows or not math.isfinite(number) or (series == "NASDAQ100" and number <= 0):
            raise ValueError(f"invalid observation for {series} on {day}")
        rows[day] = number / 100 if series == "DGS2" else number
    if not rows:
        raise ValueError(f"no eligible observations for {series}")
    return dict(sorted(rows.items()))


def make_snapshot(config, nasdaq, yields):
    cutoff = config["cutoff"]
    series = {}
    for alias, token, unit, rows in (("index_history", "NASDAQ100", "index_points", nasdaq),
                                     ("yield_history", "DGS2", "1", yields)):
        source = (f"https://alfred.stlouisfed.org/graph/alfredgraph.csv?id={token}"
                  f"&cosd={config['training_start']}&coed={config['as_of']}&vintage_date={config['as_of']}")
        series[alias] = {"dataset": f"alfred.{token}", "source": source, "unit": unit,
                         "rows": [{"day": day, "value": value, "available_at": cutoff,
                                   "revision": config["as_of"]} for day, value in rows.items()]}
    core = {"schema_version": "1", "cutoff": cutoff, "series": series}
    return encoded({**core, "version": f"fed-pit:{sha(encoded(core))}"})


def training_pairs(snapshot, horizon=1):
    if horizon not in (1, 5):
        raise ValueError('unsupported training horizon')
    series = json.loads(snapshot)['series']
    index, yields = ({row['day']: row['value'] for row in series[key]['rows']}
                     for key in ('index_history', 'yield_history'))
    sessions = sorted(index)
    windows = (pairwise(sessions) if horizon == 1 else
               ((sessions[i - horizon], sessions[i]) for i in range(horizon, len(sessions), horizon)))
    paired = [(day, yields[day] - yields[previous], index[day] / index[previous] - 1)
              for previous, day in windows if previous in yields and day in yields]
    return index, yields, paired


def fit(snapshot, config):
    horizon = config.get('fit_sessions', 1)
    index, yields, paired = training_pairs(snapshot, horizon)
    if max(index) != config["as_of"]:
        raise ValueError("index mark for valuation date is not in the exact vintage")
    if len(paired) < config["minimum_pairs"]:
        raise ValueError("too few index/yield pairs in the cutoff")
    dates, x, y = zip(*paired)
    beta, intercept = linear_regression(x, y)
    rss = sum((actual - (intercept + beta * rate)) ** 2 for rate, actual in zip(x, y, strict=True))
    sst = (len(y) - 1) * stdev(y) ** 2
    result = {"beta": beta, "intercept_not_used": intercept, "r_squared_in_sample": 1 - rss / sst,
              "observations": len(paired), "pair_range": [dates[0], dates[-1]],
              "last_index": max(index), "last_yield": max(yields), "anchor": index[config["as_of"]]}
    if horizon != 1:
        result['fit_sessions'] = horizon
    return result


def execute(config, nasdaq_csv, yield_csv, module_raw, admission):
    cutoff = config["as_of"]
    index = alfred_rows(nasdaq_csv, "NASDAQ100", cutoff, config["training_start"], cutoff)
    yields = alfred_rows(yield_csv, "DGS2", cutoff, config["training_start"], cutoff)
    snapshot = make_snapshot(config, index, yields)
    coefficients = fit(snapshot, config)
    doc = read_module(module_raw)
    if (doc.id != ROLE or doc.id != admission["id"] or doc.version != admission["version"]
            or sha(module_raw) != admission["sha256"]):
        raise ValueError("module does not match the Registry admission record")
    definition = doc.definition.model_dump(mode="json", exclude_unset=True)
    fields = {name: {"kind": "number", "unit": unit, "minimum": low, "maximum": high}
              for name, unit, low, high in (("starting_index_points", "index_points", 1, 1e7),
                                           ("index_yield_beta", "1", -100, 100),
                                           ("yield_shock_ratio", "1", -.005, .005),
                                           (FIELD, "index_points", .5, 1.5e7))}
    template = {"schema_version": "1", "timeline": {"start": config["event_date"], "end": config["evaluation_end"]},
                "fields": fields, "observed": {"index_history": {"kind": "number", "unit": "index_points", "minimum": 1},
                                               "yield_history": {"kind": "number", "unit": "1"}},
                "modules": {doc.id: definition}, "initial": {}}
    base, stress = {}, {}
    for inputs, shock in ((base, 0), (stress, config["conditional_shock_bp"] / 10_000)):
        specification = {**template, "drivers": {"starting_index_points": {"default": coefficients["anchor"]},
                       "index_yield_beta": {"default": coefficients["beta"]}, "yield_shock_ratio": {"default": shock}}}
        raw = encoded(specification)
        result = simulate(raw, snapshot)
        prices = {cutoff: coefficients["anchor"], **{row.day: row.values[FIELD] for row in result.days}}
        inputs.update(spec=raw, prices=prices, snapshot_sha256=result.snapshot_sha256,
                      specification_sha256=result.specification_sha256)
        expected = coefficients["anchor"] * (1 + coefficients["beta"] * shock)
        if any(not math.isclose(value, expected, rel_tol=1e-12) for day, value in prices.items() if day != cutoff):
            raise AssertionError("Engine output does not match admitted fixed-revaluation contract")
    if base["snapshot_sha256"] != stress["snapshot_sha256"]:
        raise AssertionError("branches use different inputs")
    return snapshot, coefficients, base, stress


def run(input_dir, output, *, config=None):
    if config is None:
        config = json.loads((HERE / "experiment.json").read_bytes())
    index_raw, yield_raw, module_raw = ((input_dir / name).read_bytes() for name in ("NASDAQ100.csv", "DGS2.csv", "module.yaml"))
    admission = json.loads((input_dir / "admission.json").read_bytes())
    if (admission.get("status") != "AUTO_VERIFIED" or admission.get("independent_review_passed") is not True
            or admission.get("other_run") != "FAILED_PRECONDITION" or not admission.get("origin_run_id")):
        raise ValueError("missing isolated, run-scoped Registry admission evidence")
    snapshot, fit_summary, base, stress = execute(config, index_raw, yield_raw, module_raw, admission)
    appended = execute(config, index_raw.rstrip() + b"\n2022-03-16,999999\n",
                       yield_raw.rstrip() + b"\n2022-03-16,50\n", module_raw, admission)
    if appended != (snapshot, fit_summary, base, stress):
        raise AssertionError("future observations affected calibration or simulation")
    rejected = []
    for label, day, published in (("future_date", config["event_date"], config["cutoff"]),
                                  ("late_revision", "2022-03-13", "2022-03-16T08:00:00-04:00")):
        bad = json.loads(snapshot)
        bad["series"]["yield_history"]["rows"].append({"day": day, "available_at": published,
                                                       "value": .99, "revision": "injected-test"})
        try:
            simulate(stress["spec"], encoded(bad))
        except SimulationError as exc:
            if exc.code != "look_ahead":
                raise
            rejected.append(label)
        else:
            raise AssertionError(f"Engine accepted {label}")
    output.mkdir(parents=True, exist_ok=True)
    identity = {"id": CASE_ID, "as_of": config["as_of"], "instrument": config["portfolio"]["instrument"],
                "unit": config["portfolio"]["unit"]}
    for name, result in (("base", base), ("stress", stress)):
        (output / f"{name}.spec.json").write_bytes(result["spec"])
        (output / f"{name}.json").write_bytes(encoded({**identity, "prices": result["prices"]}))
    (output / "snapshot.json.gz").write_bytes(gzip.compress(snapshot, mtime=0))
    (output / "module.yaml").write_bytes(module_raw)
    (output / "admission.json").write_bytes(encoded(admission))
    for name, data in (("NASDAQ100", index_raw), ("DGS2", yield_raw)):
        (output / f"{name}.csv").write_bytes(data)
    manifest = {"experiment": config, "calibration": fit_summary, "admission": admission,
                "snapshot_sha256": base["snapshot_sha256"], "source_sha256": {"NASDAQ100": sha(index_raw), "DGS2": sha(yield_raw)},
                "spec_sha256": {"base": base["specification_sha256"], "stress": stress["specification_sha256"]},
                "output_sha256": {name: sha((output / f"{name}.json").read_bytes()) for name in ("base", "stress")},
                "leakage_tests": {"appended_future_rows_invariant": True, "engine_rejected": rejected}}
    (output / "run.json").write_bytes(encoded(manifest))
    print(f"Engine: {len(stress['prices']) - 1} days after anchor, {fit_summary['observations']} training pairs. "
          f"Beta {fit_summary['beta']:.5f}; base {base['prices'][config['evaluation_end']]:.2f}; "
          f"stress {stress['prices'][config['evaluation_end']]:.2f}. Both leakage guards passed.")


def evaluate(output, official_csv, vintage):
    from historical.compare import DATA, compare

    manifest = json.loads((output / "run.json").read_bytes())
    forecasts = {}
    for name in ("base", "stress"):
        raw = (output / f"{name}.json").read_bytes()
        if sha(raw) != manifest["output_sha256"][name]:
            raise ValueError("sealed forecast changed before evaluation")
        forecasts[name] = json.loads(raw)
    config = manifest["experiment"]
    case = next(row for row in json.loads((DATA / "scenarios.json").read_bytes()) if row["id"] == CASE_ID)
    raw = official_csv.read_bytes()
    observed = alfred_rows(raw, "NASDAQ100", vintage, config["as_of"], config["evaluation_end"])
    checkpoints = [(d, observed[d]) for d in config["evaluation_dates"]]
    if checkpoints[0][1] != manifest["calibration"]["anchor"]:
        raise ValueError("evaluation and calibration vintages disagree at starting close")
    source = (f"https://alfred.stlouisfed.org/graph/alfredgraph.csv?id=NASDAQ100&cosd={config['as_of']}"
              f"&coed={config['evaluation_end']}&vintage_date={vintage}")
    reference = {"window": "dated", "source": source, "prices": checkpoints}
    results = {name: compare(case, reference, forecast)["checkpoints"] for name, forecast in forecasts.items()}
    mae = {name: mean(abs(row["error_percentage_points"]) for row in rows[1:]) for name, rows in results.items()}
    pack = {"case": CASE_ID, "actual_source": source, "actual_sha256": sha(raw), "checkpoints": results,
            "mae_pp_excluding_anchor": mae}
    (output / "observed.csv").write_bytes(raw)
    (output / "evaluation.json").write_bytes(encoded(pack))
    print(json.dumps({"actual": checkpoints, "mae_pp_excluding_anchor": mae}, ensure_ascii=False))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    plan_cmd = commands.add_parser("simulate")
    plan_cmd.add_argument("input", type=Path)
    plan_cmd.add_argument("output", type=Path)
    assess = commands.add_parser("evaluate")
    assess.add_argument("output", type=Path)
    assess.add_argument("official_csv", type=Path)
    assess.add_argument("--vintage", required=True)
    args = cli.parse_args()
    if args.command == "simulate":
        run(args.input, args.output)
    else:
        evaluate(args.output, args.official_csv, args.vintage)
