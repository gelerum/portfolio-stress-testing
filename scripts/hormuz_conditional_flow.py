"""Offline scenario 6 pilot with explicit assumptions, not a market estimate."""

import argparse
import hashlib
import json
from datetime import date, timedelta
from math import fsum, isfinite
from pathlib import Path

from probe_geopolitical_scenarios import SCENARIOS, parse_scenarios
from simulation_engine import simulate
from simulation_engine.documents import read_module
from tanker_flow_intake import (
    AFFECTED,
    CANCELLED,
    FLOW,
    UNIT,
    parse_tanker_intake,
    volume_scope,
)

MODULE_ID = "insured_tanker_transit"
MODULE_SHA256 = "828d8830dc30bbfcb828ce31cb55ddefb758295ff4b869cb56741bb448b230ff"
MODULE_PATH = (SCENARIOS.parents[2] / "services/module-registry/modules/base"
               / f"{MODULE_ID}.v1.yaml")
RESULT = "retained_tanker_oil_flow"


def evaluate(payload):
    required = {"assumption_basis", "assumption_note", "start", "scope", FLOW, AFFECTED, CANCELLED}
    if (not isinstance(payload, dict) or payload.keys() != required
            or payload["assumption_basis"] != "explicit_hypothetical"):
        raise ValueError("requires separate explicitly hypothetical inputs; no default event shock")
    if payload["scope"] != volume_scope():
        raise ValueError("requires the same Hormuz tanker cargo and period, with cancellation over affected volume")
    if not isinstance(payload["assumption_note"], str) or not payload["assumption_note"].strip():
        raise ValueError("provide the origin and interpretation of the assumptions")
    if any(type(payload[key]) not in (int, float) or not isfinite(payload[key]) or payload[key] < 0
           for key in (FLOW, AFFECTED, CANCELLED)) or any(payload[key] > 1 for key in (AFFECTED, CANCELLED)):
        raise ValueError("nonnegative finite tanker flow and two fractions in [0,1] are required")
    if not isinstance(payload["start"], str):
        raise TypeError("start must be a date string")
    start = date.fromisoformat(payload["start"])
    if start.day != 1 or start.isoformat() != payload["start"]:
        raise ValueError("start must be the first day of a calendar month in YYYY-MM-DD format")
    end_exclusive = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    end = end_exclusive - timedelta(days=1)
    days = (end_exclusive - start).days
    raw = MODULE_PATH.read_bytes()
    if hashlib.sha256(raw).hexdigest() != MODULE_SHA256:
        raise ValueError("module bytes changed; this pilot requires the pinned exact ref")
    module = read_module(raw)
    flow_field = {"kind": "number", "unit": UNIT, "minimum": 0}
    share_field = {"kind": "number", "unit": "1", "minimum": 0, "maximum": 1}
    spec = {"schema_version": "1", "timeline": {"start": start.isoformat(), "end": end.isoformat()},
            "fields": {FLOW: flow_field, AFFECTED: share_field, CANCELLED: share_field, RESULT: flow_field},
            "drivers": {key: {"default": payload[key]} for key in (FLOW, AFFECTED, CANCELLED)},
            "modules": {MODULE_ID: module.definition.model_dump(mode="json", exclude_unset=True)}}
    spec_bytes = json.dumps(spec, allow_nan=False, sort_keys=True).encode()
    snapshot = json.dumps({"schema_version": "1", "version": "hypothetical-assumptions",
                           "cutoff": f"{start.isoformat()}T00:00:00Z", "series": {}},
                          sort_keys=True).encode()
    result = simulate(spec_bytes, snapshot)
    daily = [{"day": day.day, "retained_million_bbl_per_day": day.values[RESULT]} for day in result.days]
    if len(daily) != days:
        raise ValueError("physical pilot requires every calendar day of the month")
    loss = fsum(payload[FLOW] - row["retained_million_bbl_per_day"] for row in daily)
    original = dict(parse_scenarios(SCENARIOS.read_text(encoding="utf-8")))[6]
    return {"result_type": "conditional_tanker_flow_not_event_estimate", "original_text": original,
            "start_inclusive": start.isoformat(), "end_exclusive": end_exclusive.isoformat(),
            "assumptions": payload, "module": {"id": MODULE_ID, "version": 1, "sha256": MODULE_SHA256},
            "spec_sha256": hashlib.sha256(spec_bytes).hexdigest(),
            "baseline_flow_million_bbl_per_day": payload[FLOW], "daily": daily,
            "conditional_tanker_loss_million_bbl": loss, "route_closed": False,
            "non_tanker_effect_modelled": False, "portfolio_effect_modelled": False,
            "missing_link": "No measured insurance-to-cancelled-volume mapping for this event"}


def evaluate_text(text):
    parameters = parse_tanker_intake(text)
    if parameters is None:
        raise ValueError("this intake requires the unmodified open-strait hypothesis from scenario 6")
    result = evaluate(parameters.to_explicit_assumptions())
    result["submitted_description"] = parameters.original_description
    result["submitted_description_sha256"] = hashlib.sha256(parameters.original_description.encode()).hexdigest()
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--assumptions", type=Path)
    inputs.add_argument("--description-file", type=Path, help="Unchanged hypothesis and separate explicit parameter line")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = (evaluate(json.loads(args.assumptions.read_bytes())) if args.assumptions
                  else evaluate_text(args.description_file.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2, allow_nan=False)
        file.write("\n")
    print(f"Conditional tanker loss, million bbl: {result['conditional_tanker_loss_million_bbl']:.6g}")


if __name__ == "__main__":
    main()
