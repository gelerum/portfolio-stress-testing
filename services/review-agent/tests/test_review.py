"""Exercise the two independent gates and distinguish outages from a failed review."""
import hashlib
import json
from unittest.mock import Mock

import grpc
import pytest

import server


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


def setup(raw):
    pb = server.registry_pb
    ref = pb.ModuleRef(id="transit", version=1, sha256=hashlib.sha256(raw).digest())
    registry = Mock()
    registry.GetForReview.return_value = pb.ModuleVersion(ref=ref, yaml=raw)
    registry.RecordReview.return_value = pb.ReviewReceipt(review_id="receipt")
    reviewer = server.Reviewer(registry, "w"*32, "r"*32, "http://localhost", "test")
    request = server.pb.ReviewRequest(ref=ref, suite_id="hormuz_transit", suite_version=1,
                                      requirements="Return zero during closure; use observed flow otherwise.")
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


def test_unavailable_model_never_records_verdict(monkeypatch):
    reviewer, registry, request, ctx = setup(DRAFT)
    monkeypatch.setattr(server, "assess", Mock(side_effect=server.InvalidVerdict()))
    with pytest.raises(RuntimeError, match="RPC aborted"):
        reviewer.Review(request, ctx)
    assert ctx.abort.call_args.args[0] == grpc.StatusCode.UNAVAILABLE
    registry.RecordReview.assert_not_called()
