import hashlib
import json

import pytest
from review_policy import review_plan
from scenario_runner import LIBRARY, run_review, run_suite_bytes
from simulation_engine.documents import read_module


@pytest.mark.parametrize(("module_id", "version", "expected"), [
    ("oil_price", 5, [20, -16]), ("portfolio", 5, [460, -368]),
])
def test_active_event_suites_measure_signed_shock_effect(module_id, version, expected):
    raw = (LIBRARY / f"{module_id}.v{version}.yaml").read_bytes()
    plan = review_plan(module_id)
    report, _ = run_review(raw, read_module(raw).definition.model_dump(mode="json", exclude_unset=True), plan)
    assert report["passed"]
    effects = [case for suite in report["suites"] for case in suite["cases"] if "comparison" in case]
    assert [case["actual"]["series"]["2026-02-27"] for case in effects] == expected
    assert all(case["comparison"] == "stress_minus_baseline" and
               case["baseline_specification_sha256"] != case["specification_sha256"] for case in effects)


def test_level_passes_but_missing_small_shock_fails(tmp_path):
    first, last = "2026-02-26", "2026-02-27"
    snapshot = json.dumps({"schema_version": "1", "version": "test", "cutoff": first + "T00:00:00Z",
                           "series": {}}).encode()
    (tmp_path / "snapshot.json").write_bytes(snapshot)
    fields = {name: {"kind": "number", "unit": "USD/bbl"} for name in ("driver", "price")}
    suite = {"id": "small_shock", "version": 1,
             "snapshot": {"file": "snapshot.json", "sha256": hashlib.sha256(snapshot).hexdigest()},
             "specification": {"schema_version": "1", "timeline": {"start": first, "end": last},
                               "fields": fields, "drivers": {"driver": {"default": 100, "periods": [
                                   {"start": last, "end": last, "value": 101}]}}},
             "cases": [{"name": "level", "field": "price", "expected": {"series": {first: 100, last: 101}}},
                       {"name": "effect", "field": "price", "baseline_drivers": ["driver"],
                        "expected": {"series": {first: 0, last: 1}}}]}
    formula = {"schema_version": "1", "id": "small_shock", "version": 1,
               "definition": {"outputs": {"price": {"op": "literal", "value": 100, "unit": "USD/bbl"}}}}
    report = run_suite_bytes(json.dumps(formula).encode(), json.dumps(suite).encode(), suite_dir=tmp_path)
    level, effect = report["cases"]
    assert level["passed"] and not effect["passed"] and not report["passed"]
    assert level["metrics"]["max_normalized_error_pct"] == pytest.approx(100 / 101)
    assert effect["metrics"]["max_normalized_error_pct"] == 100
    assert effect["failed_date"] == last
    assert level["specification_sha256"] == effect["specification_sha256"]
    assert level["snapshot_sha256"] == effect["snapshot_sha256"]

    suite["cases"][1]["baseline_drivers"] = ["missing"]
    with pytest.raises(ValueError, match="no stress periods"):
        run_suite_bytes(json.dumps(formula).encode(), json.dumps(suite).encode(), suite_dir=tmp_path)
