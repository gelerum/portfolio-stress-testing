import json
from pathlib import Path

import pytest
import review_policy
from review_agent import issuer_contract
from review_candidates import candidates
from scenario_catalog import ScenarioCheck, load_catalog, select_checks
from scenario_runner import LIBRARY, load_suite_bytes, run_review
from simulation_engine.documents import read_module

CATALOG = review_policy.SCENARIOS / "event-catalog.json"


@pytest.mark.parametrize("module_id", sorted(review_policy.MODULE_ROLES))
def test_each_role_candidate_runs_in_two_events(module_id):
    raw = candidates()[module_id]
    plan = review_policy.review_plan(module_id)
    report, _ = run_review(raw, read_module(raw).definition.model_dump(mode="json", exclude_unset=True), plan)
    assert report["passed"]
    assert len(report["scenario_ids"]) >= 2
    event_suites = [suite for suite in report["suites"] if "scenario_id" in suite]
    assert {suite["scenario_id"] for suite in event_suites} == set(report["scenario_ids"])
    assert all(suite["channel_id"] and suite["module"]["id"] == module_id for suite in event_suites)


@pytest.mark.parametrize("module_id, driver", [
    ("political_risk_discount", "political_risk_premium_delta_ratio"),
    ("oil_sales_revenue", "oil_sales_loss_fraction"),
    ("insured_tanker_transit", "affected_insurance_volume_share"),
    ("insured_tanker_transit", "unreplaced_cancelled_volume_share"),
])
def test_conditional_review_rejects_ignoring_the_event_shock(module_id, driver):
    raw = candidates()[module_id]
    ignored = raw.replace(f"{{op: current, name: {driver}}}".encode(), b"{op: literal, value: 0, unit: '1'}")
    assert ignored != raw
    definition = read_module(ignored).definition.model_dump(mode="json", exclude_unset=True)
    report, _ = run_review(ignored, definition, review_policy.review_plan(module_id))
    assert not report["passed"]
    assert len(report["scenario_ids"]) == 2
    assert all(not suite["passed"] for suite in report["suites"])


def test_tanker_review_rejects_small_extra_loss_below_default_tolerance():
    module_id = "insured_tanker_transit"
    raw = candidates()[module_id]
    altered = raw.replace(b"value: 1, unit:", b"value: 0.995, unit:")
    assert altered != raw
    definition = read_module(altered).definition.model_dump(mode="json", exclude_unset=True)
    report, _ = run_review(altered, definition, review_policy.review_plan(module_id))
    assert not report["passed"]
    assert len(report["suites"]) == 2
    assert all(not suite["passed"] and suite["version"] == 2 for suite in report["suites"])


@pytest.mark.parametrize("role, pairs, effects", [
    ("equity_price_level", {f"asset_price_{ticker}": (f"starting_asset_price_{ticker}", f"equity_price_ratio_{ticker}")
                            for ticker in ("YDEX", "SBER", "NLMK", "T")},
     [[-50, -125, -8, -250], [30, 200, 6, 500]]),
    (issuer_contract.ROLE, {issuer_contract.OUTPUT: (issuer_contract.BALANCE, issuer_contract.DELTA)}, [[-20000], [90000]]),
])
def test_runtime_role_runs_on_both_events_and_checks_every_output(role, pairs, effects):
    outputs = {name: {"op": "multiply", "args": [{"op": "current", "name": arg} for arg in args]}
               for name, args in pairs.items()}
    definition = {"outputs": outputs}
    raw = json.dumps({"id": role, "schema_version": "1", "version": 1, "definition": definition}).encode()
    plan = review_policy.review_plan(role)
    report, _ = run_review(raw, definition, plan)
    assert report["passed"]
    event_suites = [suite for suite in report["suites"] if "scenario_id" in suite]
    assert len(event_suites) == 2
    for suite, expected in zip(event_suites, effects, strict=True):
        rows = [case for case in suite["cases"] if case.get("comparison") == "stress_minus_baseline"]
        assert {case["field"] for case in rows} == outputs.keys()
        assert [case["actual"]["series"]["2025-03-02"] for case in rows] == expected


def test_regional_event_pins_its_fixture():
    _, _, checks = review_policy.review_plan("base_brent")
    path = checks[0].suite
    raw = json.loads(path.read_bytes())
    assert load_suite_bytes(path.read_bytes(), suite_dir=path.parent)[0]["id"] == raw["id"]
    raw["fixture_base"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="fixture digest mismatch"):
        load_suite_bytes(json.dumps(raw).encode(), suite_dir=path.parent)


def test_different_module_id_can_implement_same_role(monkeypatch):
    monkeypatch.setitem(review_policy.MODULE_ROLES, "alternative_brent", ("brent_repricing", "oil_price"))
    raw = (LIBRARY / "oil_price.v5.yaml").read_bytes().replace(b"id: oil_price", b"id: alternative_brent")
    plan = review_policy.review_plan("alternative_brent")
    report, _ = run_review(raw, {}, plan)
    assert report["passed"] and report["role"] == "brent_repricing"
    assert {suite["module"]["id"] for suite in report["suites"]} == {"alternative_brent"}


def test_multiple_checks_under_same_event_do_not_meet_minimum():
    checks = {"role": (ScenarioCheck("event", "a", Path("suite-a")),
                       ScenarioCheck("event", "b", Path("suite-b")))}
    with pytest.raises(ValueError, match="1 executable events; requires 2"):
        select_checks("module", {"module": ("role", "module")}, checks)


@pytest.mark.parametrize("problem,match", [
    ("reuse", "reused scenario suite"), ("older_version", "reused scenario suite"),
    ("other_role", "invalid scenario suite"),
    ("historical", "not an executable fixture"),
])
def test_catalog_rejects_invalid_scenario_bindings(tmp_path, problem, match):
    data = json.loads(CATALOG.read_bytes())
    first = data["scenarios"]["hormuz-closure"]["channels"]["oil_supply"]["roles"]
    second = data["scenarios"]["tanker-grounding"]["channels"]["oil_supply"]["roles"]
    if problem == "reuse":
        second["oil_transit_flow"] = first["oil_transit_flow"]
    elif problem == "older_version":
        second["oil_transit_flow"] = [{"id": "hormuz_transit", "version": 1}]
    elif problem == "other_role":
        first["oil_transit_flow"], first["available_oil_supply"] = first["available_oil_supply"], first["oil_transit_flow"]
    else:
        data["scenarios"]["hormuz-closure"]["kind"] = "historical"
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match=match):
        load_catalog(path, review_policy.SUITES, review_policy.REVIEW_POLICY.keys() | review_policy.PARAMETERIZED_ROLES)


def test_historical_event_ids_match_reference_catalog():
    source = CATALOG.parents[1] / "historical/v1/scenarios.json"
    historical_ids = {row["id"] for row in json.loads(source.read_text())}
    data = json.loads(CATALOG.read_bytes())
    assert historical_ids == {name for name, row in data["scenarios"].items() if row["kind"] == "historical"}
