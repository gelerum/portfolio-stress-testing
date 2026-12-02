"""Reprice a hypothetical zero-coupon RUB portfolio from a local CBR curve snapshot."""

import argparse
import hashlib
import json
from datetime import date, timedelta
from functools import cache
from math import fsum
from pathlib import Path

from engine_snapshot import Binding, prepare_engine_inputs
from simulation_engine import simulate
from simulation_engine.documents import read_module

TENORS = {"2y": 2, "5y": 5, "10y": 10}
CAPITAL = 1_000_000
WEIGHTS = {"hold-10y": {"10y": 1.0}, "shorten-to-2y": {"2y": 0.2, "10y": 0.8}}


MODULE_ID = "ofz_zero_coupon"
MODULE_SHA256 = "ff79621c156617e0b8a9ae0127f6f8d43cb12e13701d43780528b82efe394c56"
MODULE_PATH = Path(__file__).resolve().parents[1] / "services/module-registry/modules/base/ofz_zero_coupon.v1.yaml"


@cache
def _module():
    raw = MODULE_PATH.read_bytes()
    document = read_module(raw)
    if (document.id, document.version, hashlib.sha256(raw).hexdigest()) != (MODULE_ID, 1, MODULE_SHA256):
        raise ValueError("unexpected OFZ module identity")
    return document.definition.model_dump(mode="json", exclude_unset=True)


def _engine_value(cutoff, snapshot, value, years, yield_pct, shock_bp):
    day = cutoff[:10]
    attrs = {"ofz_start_value_rub": ("RUB", 0, None, value),
             "ofz_maturity_years": ("1", 0.01, 30, years),
             "ofz_yield_pct": ("pct", -50, 100, yield_pct),
             "ofz_shock_bp": ("bp", -500, 500, shock_bp)}
    fields = {name: {"kind": "number", "unit": unit, "minimum": low, "maximum": high}
              for name, (unit, low, high, _) in attrs.items()}
    fields["ofz_position_value_rub"] = {"kind": "number", "unit": "RUB", "minimum": 0}
    spec = {"schema_version": "1", "timeline": {"start": day, "end": day}, "fields": fields,
            "drivers": {name: {"default": row[-1]} for name, row in attrs.items()},
            "modules": {MODULE_ID: _module()}}
    return simulate(json.dumps(spec, allow_nan=False).encode(), snapshot).days[0].values["ofz_position_value_rub"]


def reprice(curve, shock_by_tenor, cutoff, snapshot):
    if set(shock_by_tenor) != set(TENORS):
        raise ValueError("supply exactly one shock for each curve tenor")
    result = {}
    for name, weights in WEIGHTS.items():
        contributions = {}
        for tenor, weight in weights.items():
            value = CAPITAL * weight
            shocked = _engine_value(cutoff, snapshot, value, TENORS[tenor], curve[tenor], shock_by_tenor[tenor])
            contributions[tenor] = shocked - value
        delta = fsum(contributions.values())
        result[name] = {"base_rub": CAPITAL, "stress_rub": CAPITAL + delta, "delta_rub": delta,
                        "position_contributions_rub": contributions}
    return result


def run(start, *, max_age_days=7):
    if max_age_days < 1:
        raise ValueError("max_age_days must be positive")
    series = {"policy_rate": Binding("cbr.key_rate", "pct"), "ruonia": Binding("cbr.ruonia", "pct"),
              **{tenor: Binding(f"cbr.ofz_zcyc.{tenor}", "pct") for tenor in TENORS}}
    snapshot, inputs = prepare_engine_inputs({}, series, history_start=start - timedelta(days=max_age_days),
                                             simulation_start=start)
    if len({inputs[tenor]["day"] for tenor in TENORS}) != 1:
        raise ValueError("curve points must come from the same observation date")
    curve = {tenor: inputs[tenor]["value"] for tenor in TENORS}
    scenarios = {}
    cutoff = json.loads(snapshot)["cutoff"]
    variants = {str(bp): dict.fromkeys(TENORS, bp) for bp in (-100, 0, 100)}
    variants["front-end-up"] = {"2y": 150, "5y": 75, "10y": 0}
    variants["long-end-up"] = {"2y": 0, "5y": 50, "10y": 100}
    for name, shock in variants.items():
        results = reprice(curve, shock, cutoff, snapshot)
        scenarios[name] = {"shock_bp_by_tenor": shock, "portfolios": results,
                           "shift_minus_hold_rub": (results["shorten-to-2y"]["stress_rub"]
                                                    - results["hold-10y"]["stress_rub"])}
    return {"as_of": start.isoformat(), "snapshot_sha256": hashlib.sha256(snapshot).hexdigest(),
            "module": {"id": MODULE_ID, "version": 1, "sha256": MODULE_SHA256},
            "observations": inputs, "curve_shift_bp": scenarios,
            "assumptions": ["Synthetic zero-coupon RUB holdings; no specific issue or trade.",
                            "Illustrative annual effective discounting; no time passes, no carry, fees or taxes.",
                            "Yield curve shifts are hypothetical; key rate and RUONIA are context, not causal inputs.",
                            "Official daily tables; publication times and past revisions are not verified."]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.start), indent=2, allow_nan=False))
