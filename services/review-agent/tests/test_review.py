"""Exercise the two independent gates and distinguish outages from a failed review."""
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import grpc
import pytest

import server
from review_policy import POLICY_SHA256, SUITES, load_policy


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


@pytest.mark.parametrize("role,version,suite_version", [("oil_supply", 1, 2), ("oil_price", 5, 3)])
def test_review_selects_role_suite_and_records_digests(monkeypatch, role, version, suite_version):
    raw = (Path(server.__file__).parent / f"../module-registry/modules/base/{role}.v{version}.yaml").read_bytes()
    reviewer, registry, request, ctx = setup(raw, role, version)
    model = Mock(return_value={"passed": True, "reason": "model assessment"})
    monkeypatch.setattr(server, "assess", model)
    assert reviewer.Review(request, ctx).outcome == server.registry_pb.PASSED
    evidence = json.loads(registry.RecordReview.call_args.args[0].evidence_json)
    suite_id = f"hormuz_{role}"
    suite = evidence["tests"]["suites"][0]
    suite_path = SUITES[(suite_id, suite_version)]
    assert evidence["role"] == role and evidence["policy_sha256"] == POLICY_SHA256
    assert (suite["suite"], suite["version"]) == (suite_id, suite_version)
    assert suite["module"]["sha256"] == request.ref.sha256.hex()
    assert suite["suite_sha256"] == hashlib.sha256(suite_path.read_bytes()).hexdigest()
    assert model.call_args.args[3][0][0]["id"] == suite_id
    if role == "oil_supply":
        assert suite["cases"][0]["snapshot_sha256"] == hashlib.sha256(
            suite_path.with_name("snapshot.json").read_bytes()).hexdigest()


def test_one_failed_required_suite_blocks_semantic_review(monkeypatch):
    reviewer, registry, request, ctx = setup(DRAFT)
    one, two = (SUITES["hormuz_transit", v] for v in (1, 2))
    monkeypatch.setitem(server.REVIEW_POLICY, "transit", (one, two))
    run = server.run_suite
    runner = Mock(side_effect=lambda raw, path: run(raw if path == one else raw.replace(b"value: 0", b"value: 1"), path))
    model = Mock()
    monkeypatch.setattr(server, "run_suite", runner)
    monkeypatch.setattr(server, "assess", model)
    assert reviewer.Review(request, ctx).outcome == server.registry_pb.FAILED
    assert [call.args[1] for call in runner.call_args_list] == [one, two]
    model.assert_not_called()
    evidence = json.loads(registry.RecordReview.call_args.args[0].evidence_json)
    assert [suite["passed"] for suite in evidence["tests"]["suites"]] == [True, False]


@pytest.mark.parametrize("refs", [[], [{"id": "missing", "version": 1}],
                                  [{"id": "hormuz_oil_price", "version": 3}]])
def test_invalid_policy_fails_to_load(tmp_path, refs):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"schema_version": 1, "modules": {"oil_supply": refs}}))
    with pytest.raises(ValueError):
        load_policy(SUITES, path)


def test_unavailable_model_never_records_verdict(monkeypatch):
    reviewer, registry, request, ctx = setup(DRAFT)
    monkeypatch.setattr(server, "assess", Mock(side_effect=server.InvalidVerdict()))
    with pytest.raises(RuntimeError, match="RPC aborted"):
        reviewer.Review(request, ctx)
    assert ctx.abort.call_args.args[0] == grpc.StatusCode.UNAVAILABLE
    registry.RecordReview.assert_not_called()
