"""Exercise the two independent gates and distinguish outages from a failed review."""
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError

import grpc
import pytest
import server
from review_policy import (
    CATALOG_SHA256,
    POLICY_SHA256,
    SCENARIO_CHECKS,
    SUITES,
    load_policy,
)

DRAFT = b"""schema_version: '1'
id: transit
version: 1
definition:
  inputs:
    flow: {dataset: eia.hormuz_oil_flow, kind: number, unit: million_bbl/day}
  outputs:
    transit_flow:
      op: if
      args:
        - {op: current, name: closed}
        - {op: literal, value: 0, unit: million_bbl/day}
        - {op: observed, name: flow, days: 1}
"""


def setup(raw, module_id="transit", version=1):
    pb = server.registry_pb
    ref = pb.ModuleRef(id=module_id, version=version, sha256=hashlib.sha256(raw).digest())
    registry = Mock()
    registry.GetForReview.return_value = pb.ModuleVersion(ref=ref, yaml=raw)
    registry.RecordReview.return_value = pb.ReviewReceipt(review_id="receipt")
    reviewer = server.Reviewer(registry, "w"*32, "r"*32, "http://localhost", "test")
    request = server.pb.ReviewRequest(ref=ref)
    ctx = Mock()
    ctx.invocation_metadata.return_value = [("authorization", "Bearer " + "w"*32)]
    ctx.time_remaining.return_value = 30
    ctx.abort.side_effect = RuntimeError("RPC aborted")
    return reviewer, registry, request, ctx


@pytest.mark.parametrize("test_pass,model_pass", [(True, True), (True, False), (False, True)])
def test_recorded_verdict_requires_both_checks(monkeypatch, test_pass, model_pass):
    raw = DRAFT if test_pass else DRAFT.replace(b"value: 0", b"value: 1")
    reviewer, registry, request, ctx = setup(raw)
    model = Mock(return_value={"passed": model_pass, "reason": "model assessment"})
    monkeypatch.setattr(server, "assess", model)
    result = reviewer.Review(request, ctx)
    record = registry.RecordReview.call_args.args[0]
    evidence = json.loads(record.evidence_json)
    assert record.ref == request.ref and result.review_id == "receipt"
    assert record.outcome == (server.registry_pb.PASSED if test_pass and model_pass else server.registry_pb.FAILED)
    assert record.outcome == result.outcome and evidence["reason"] == result.reason
    assert model.call_count == int(test_pass)
    assert evidence["tests"]["passed"] is test_pass
    if not test_pass:
        assert "2026-03-01" in result.reason and "1.0" in result.reason
        assert "формулу" in result.repair_hint
        assert "2026-03-01" not in result.repair_hint and "1.0" not in result.repair_hint
    else:
        assert result.repair_hint == ("" if model_pass else "model assessment")


@pytest.mark.parametrize("role,tickers", [("leader", ("SBER",)), ("followers", ("YDEX", "NLMK"))])
def test_direct_equity_suites_accept_formula_and_reject_constant(role, tickers):
    from scenario_runner import run_suite

    module_id = f"equity_shock_{role}"
    suite = SUITES[(module_id, 1)]
    outputs = {f"asset_price_{ticker}": {"op": "multiply", "args": [
        {"op": "current", "name": f"starting_asset_price_{ticker}"},
        {"op": "current", "name": f"equity_price_ratio_{ticker}"},
    ]} for ticker in tickers}
    draft = {"schema_version": "1", "id": module_id, "version": 1, "definition": {"outputs": outputs}}
    assert run_suite(json.dumps(draft).encode(), suite)["passed"]
    fixed_marks = {"SBER": 320, "YDEX": 4000, "NLMK": 100}
    for ticker in tickers:
        field = f"asset_price_{ticker}"
        formula = outputs[field]
        constant = {"op": "literal", "value": fixed_marks[ticker], "unit": "RUB/share"}
        outputs[field] = {"op": "multiply", "args": [constant, formula["args"][1]]}
        assert not run_suite(json.dumps(draft).encode(), suite)["passed"], f"Hard-coded {ticker} mark passed"
        outputs[field] = formula


def test_unknown_role_cannot_nominate_suite():
    reviewer, registry, request, ctx = setup(DRAFT, "unmapped")
    assert set(request.DESCRIPTOR.fields_by_name) == {"ref"}
    with pytest.raises(RuntimeError, match="RPC aborted"):
        reviewer.Review(request, ctx)
    assert ctx.abort.call_args.args[0] == grpc.StatusCode.FAILED_PRECONDITION
    registry.GetForReview.assert_not_called()
    registry.RecordReview.assert_not_called()


@pytest.mark.parametrize("module_id,role,version,suite_version,events", [
    ("oil_supply", "available_oil_supply", 1, 2, ["hormuz-closure", "tanker-grounding"]),
    ("oil_price", "brent_repricing", 5, 4, ["hormuz-closure", "producer-output-expansion"]),
])
def test_review_selects_role_suite_and_records_digests(monkeypatch, module_id, role, version, suite_version, events):
    raw = (Path(server.__file__).parent / f"../module-registry/modules/base/{module_id}.v{version}.yaml").read_bytes()
    reviewer, registry, request, ctx = setup(raw, module_id, version)
    model = Mock(return_value={"passed": True, "reason": "model assessment"})
    monkeypatch.setattr(server, "assess", model)
    assert reviewer.Review(request, ctx).outcome == server.registry_pb.PASSED
    evidence = json.loads(registry.RecordReview.call_args.args[0].evidence_json)
    suite_id = f"hormuz_{module_id}"
    suite = evidence["tests"]["suites"][0]
    suite_path = SUITES[(suite_id, suite_version)]
    assert evidence["role"] == role and evidence["policy_sha256"] == POLICY_SHA256
    assert evidence["catalog_sha256"] == CATALOG_SHA256
    assert evidence["scenario_ids"] == events
    assert [s["scenario_id"] for s in evidence["tests"]["suites"]] == events
    assert (suite["suite"], suite["version"]) == (suite_id, suite_version)
    assert suite["module"]["sha256"] == request.ref.sha256.hex()
    assert suite["suite_sha256"] == hashlib.sha256(suite_path.read_bytes()).hexdigest()
    assert evidence["scoring_policy_sha256"] == suite["scoring_policy_sha256"]
    assert evidence["scoring_policy"]["max_normalized_error_pct"] == 1
    assert suite["cases"][0]["metrics"]["max_normalized_error_pct"] == 0
    assert [suite["scenario_id"] for suite, _ in model.call_args.args[3]] == events
    if module_id == "oil_supply":
        assert suite["cases"][0]["snapshot_sha256"] == hashlib.sha256(
            suite_path.with_name("snapshot.json").read_bytes()).hexdigest()


def test_one_failed_required_event_blocks_semantic_review(monkeypatch):
    raw = (Path(server.__file__).parent / "../module-registry/modules/base/oil_supply.v1.yaml").read_bytes()
    raw = raw.replace(b"{op: current, name: world_baseline_supply}",
                      b"{op: literal, value: 100, unit: million_bbl/day}")
    reviewer, registry, request, ctx = setup(raw, "oil_supply")
    model = Mock()
    monkeypatch.setattr(server, "assess", model)
    result = reviewer.Review(request, ctx)
    assert result.outcome == server.registry_pb.FAILED
    assert "tanker-grounding" in result.reason
    model.assert_not_called()
    evidence = json.loads(registry.RecordReview.call_args.args[0].evidence_json)
    assert [suite["passed"] for suite in evidence["tests"]["suites"]] == [True, False]


def test_component_policy_alone_cannot_admit_a_module(monkeypatch):
    monkeypatch.delitem(SCENARIO_CHECKS, "base_brent")
    reviewer, registry, request, ctx = setup(DRAFT, "base_brent")
    with pytest.raises(RuntimeError, match="RPC aborted"):
        reviewer.Review(request, ctx)
    code, detail = ctx.abort.call_args.args
    assert code == grpc.StatusCode.FAILED_PRECONDITION
    assert "0 executable events; requires 2" in detail
    registry.GetForReview.assert_not_called()
    registry.RecordReview.assert_not_called()


@pytest.mark.parametrize("refs", [[], [{"id": "missing", "version": 1}],
                                  [{"id": "hormuz_oil_price", "version": 3}]])
def test_invalid_policy_fails_to_load(tmp_path, refs):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"schema_version": 1, "modules": {"oil_supply": refs}}))
    with pytest.raises(ValueError):
        load_policy(SUITES, path)


def test_busy_gateway_retries_without_recording_a_failure(monkeypatch):
    reviewer, registry, request, ctx = setup(DRAFT)
    busy = HTTPError("http://localhost", 429, "busy", {}, None)
    model = Mock(side_effect=[busy, busy, {"passed": True, "reason": "model assessment"}])
    sleep = Mock()
    monkeypatch.setattr(server, "assess", model)
    monkeypatch.setattr(server.time, "sleep", sleep)
    assert reviewer.Review(request, ctx).outcome == server.registry_pb.PASSED
    assert model.call_count == 3
    assert [call.args[0] for call in sleep.call_args_list] == [1, 2]
    assert registry.RecordReview.call_count == 1


def test_persistent_rate_limit_is_not_a_failed_module_review(monkeypatch):
    reviewer, registry, request, ctx = setup(DRAFT)
    monkeypatch.setattr(server, "assess", Mock(side_effect=HTTPError("http://localhost", 429, "busy", {}, None)))
    monkeypatch.setattr(server.time, "sleep", Mock())
    with pytest.raises(RuntimeError, match="RPC aborted"):
        reviewer.Review(request, ctx)
    assert ctx.abort.call_args.args[0] == grpc.StatusCode.RESOURCE_EXHAUSTED
    registry.RecordReview.assert_not_called()


def test_unavailable_model_never_records_verdict(monkeypatch):
    reviewer, registry, request, ctx = setup(DRAFT)
    monkeypatch.setattr(server, "assess", Mock(side_effect=server.InvalidVerdict()))
    with pytest.raises(RuntimeError, match="RPC aborted"):
        reviewer.Review(request, ctx)
    assert ctx.abort.call_args.args[0] == grpc.StatusCode.UNAVAILABLE
    registry.RecordReview.assert_not_called()
