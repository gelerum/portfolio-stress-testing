import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from unittest.mock import Mock

import grpc
import pytest
from simulation_engine import SimulationError, simulate
from simulation_engine.documents import read_module

from t_module_builder.gateway import Gateway
from t_module_builder.server import EXAMPLE, Builder, pb, registry_pb, rpc

RUN = "29c62e46-a343-4a38-899a-e8cfea94fa31"
WORKFLOW = "w" * 32
REGISTRY = "r" * 32
AUTH = (("authorization", f"Bearer {WORKFLOW}"),)
DRAFT = """schema_version: '1'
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


@pytest.fixture
def service():
    gateway = Gateway("http://llm-gateway:8080/v1", "test-model", EXAMPLE.read_text(encoding="utf-8"))
    registry = Mock()
    server = grpc.server(ThreadPoolExecutor(max_workers=1))
    rpc.add_ModuleBuilderServicer_to_server(Builder(gateway, registry, WORKFLOW, REGISTRY), server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    request = pb.BuildRequest(origin_run_id=RUN, module_id="transit", version=1, outputs=["transit_flow"],
                              requirements="Closed: zero. Open: oil flow from the day before start.")
    try:
        with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
            yield rpc.ModuleBuilderStub(channel), registry, request
    finally:
        server.stop(0).wait()


def completion(body):
    return BytesIO(json.dumps({"choices": [{"message": {"content": body}}]}).encode())


def test_repair_register_and_simulate(service, monkeypatch):
    stub, registry, request = service
    model = Mock(side_effect=[completion("bad response"), completion(json.dumps({"module_yaml": DRAFT}))])
    monkeypatch.setattr("t_module_builder.gateway.urlopen", model)
    expected = registry_pb.ModuleRef(id="transit", version=1, sha256=hashlib.sha256(DRAFT.encode()).digest())
    registry.Register.return_value = registry_pb.ModuleVersion(ref=expected, status=registry_pb.UNVERIFIED)
    assert stub.Build(request, metadata=AUTH, timeout=10) == expected
    assert model.call_count == 2
    assert all(call.args[0].get_header("X-llm-agent") == "module-builder" for call in model.call_args_list)
    payload = json.loads(model.call_args.args[0].data)
    assert payload["model"] == "test-model"
    assert "validation error" in payload["messages"][-1]["content"]
    registration = registry.Register.call_args.args[0]
    assert registration.origin_run_id == RUN
    assert registry.Register.call_args.kwargs["metadata"] == (("authorization", f"Bearer {REGISTRY}"),)

    doc = read_module(registration.yaml)
    field = {"kind": "number", "unit": "million_bbl/day"}
    spec = {"schema_version": "1", "timeline": {"start": "2026-02-28", "end": "2026-03-01"},
            "fields": {"closed": {"kind": "bool"}, "transit_flow": field}, "observed": {"flow": field},
            "drivers": {"closed": {"default": False, "periods": [
                {"start": "2026-03-01", "end": "2026-03-01", "value": True}]}},
            "modules": {"transit": doc.definition.model_dump(mode="json", exclude_unset=True)}}
    snapshot = {"schema_version": "1", "version": "test", "cutoff": "2026-02-28T00:00:00Z",
                "series": {"flow": {"source": "fixture", "unit": field["unit"], "dataset": "eia.hormuz_oil_flow",
                                    "rows": [{"day": "2026-02-27", "available_at": "2026-02-27T12:00:00Z",
                                              "revision": "1", "value": 20}]}}}
    encoded = json.dumps(spec).encode()
    result = simulate(encoded, json.dumps(snapshot).encode())
    assert [day.values["transit_flow"] for day in result.days] == [20, 0]
    snapshot["series"] = {}
    with pytest.raises(SimulationError, match="snapshot_fields"):
        simulate(encoded, json.dumps(snapshot).encode())


@pytest.mark.parametrize("draft", [DRAFT.replace("id: transit", "id: unexpected"),
                                   DRAFT.replace("transit_flow:", "other:"), "bad: ["])
def test_invalid_draft_never_registered(service, monkeypatch, draft):
    stub, registry, request = service
    model = Mock(side_effect=lambda *a, **kw: completion(json.dumps({"module_yaml": draft})))
    monkeypatch.setattr("t_module_builder.gateway.urlopen", model)
    with pytest.raises(grpc.RpcError) as exc:
        stub.Build(request, metadata=AUTH, timeout=10)
    assert exc.value.code() == grpc.StatusCode.FAILED_PRECONDITION
    assert model.call_count == 2
    registry.Register.assert_not_called()


@pytest.mark.parametrize("draft", [DRAFT.replace("name: closed", "name: unknown_flag"),
                                   DRAFT.replace("eia.hormuz_oil_flow", "fake.series"),
                                   DRAFT.replace("kind: number", "kind: bool").replace("unit: million_bbl/day}", "unit: '1'}", 1)])
def test_scope_blocks_invented_fields_and_bindings(service, monkeypatch, draft):
    stub, registry, request = service
    request.scope.fields.extend(["closed", "transit_flow"])
    request.scope.observed["flow"].CopyFrom(pb.ObservedInput(dataset="eia.hormuz_oil_flow", kind="number",
                                                            unit="million_bbl/day"))
    model = Mock(side_effect=lambda *a, **kw: completion(json.dumps({"module_yaml": draft})))
    monkeypatch.setattr("t_module_builder.gateway.urlopen", model)
    with pytest.raises(grpc.RpcError) as exc:
        stub.Build(request, metadata=AUTH, timeout=10)
    assert exc.value.code() == grpc.StatusCode.FAILED_PRECONDITION
    assert model.call_count == 2
    registry.Register.assert_not_called()


def test_scope_accepts_new_bond_role_with_no_external_inputs(service, monkeypatch):
    stub, registry, request = service
    request.module_id = "fixed_bond_two_flows"
    request.requirements = "Discount each of two dated RUB payments and multiply by the fixed quantity."
    raw = (EXAMPLE.parent / "fixed_bond_two_flows.v1.yaml").read_bytes()
    doc = read_module(raw)
    request.outputs[:] = sorted(doc.definition.outputs)
    request.scope.fields.extend([*request.outputs, "bond_flow_1_rub", "bond_flow_2_rub", "bond_flow_1_years",
                                 "bond_flow_2_years", "bond_quantity", "bond_ytm_pct", "bond_yield_shock_bp"])
    model = Mock(return_value=completion(json.dumps({"module_yaml": raw.decode()})))
    monkeypatch.setattr("t_module_builder.gateway.urlopen", model)
    expected = registry_pb.ModuleRef(id=request.module_id, version=1, sha256=hashlib.sha256(raw).digest())
    registry.Register.return_value = registry_pb.ModuleVersion(ref=expected, status=registry_pb.UNVERIFIED)
    assert stub.Build(request, metadata=AUTH, timeout=10) == expected
    payload = json.loads(model.call_args.args[0].data)
    sent = json.loads(payload["messages"][1]["content"])
    assert sent["scenario_scope"] == {"fields": sorted(request.scope.fields), "observed": {}}
    assert registry.Register.call_args.args[0].yaml == raw


def test_review_feedback_informs_new_draft_without_changing_contract(service, monkeypatch):
    stub, registry, request = service
    request.version = 2
    request.review_feedback.CopyFrom(pb.ReviewFeedback(
        rejected_ref=registry_pb.ModuleRef(id="transit", version=1, sha256=b"a" * 32),
        review_id="review-1", hint="Fix the sign according to the contract."))
    raw = DRAFT.replace("version: 1", "version: 2")
    model = Mock(return_value=completion(json.dumps({"module_yaml": raw})))
    monkeypatch.setattr("t_module_builder.gateway.urlopen", model)
    expected = registry_pb.ModuleRef(id="transit", version=2, sha256=hashlib.sha256(raw.encode()).digest())
    registry.Register.return_value = registry_pb.ModuleVersion(ref=expected, status=registry_pb.UNVERIFIED)
    assert stub.Build(request, metadata=AUTH, timeout=10) == expected
    payload = json.loads(model.call_args.args[0].data)
    task = json.loads(payload["messages"][1]["content"])
    assert task["version"] == 2 and task["requirements"] == request.requirements
    assert task["review_feedback"] == {"review_id": "review-1", "rejected_version": 1,
                                       "rejected_sha256": (b"a" * 32).hex(), "hint": request.review_feedback.hint}
    assert registry.Register.call_args.args[0].origin_run_id == RUN
    request.review_feedback.rejected_ref.version = request.version
    with pytest.raises(grpc.RpcError) as error:
        stub.Build(request, metadata=AUTH, timeout=10)
    assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT
    model.assert_called_once()
    registry.Register.assert_called_once()


def test_reject_before_llm(service, monkeypatch):
    stub, registry, request = service
    model = Mock()
    monkeypatch.setattr("t_module_builder.gateway.urlopen", model)
    for auth, code in [((), grpc.StatusCode.PERMISSION_DENIED), (AUTH, grpc.StatusCode.INVALID_ARGUMENT)]:
        request.origin_run_id = "invalid"
        with pytest.raises(grpc.RpcError) as exc:
            stub.Build(request, metadata=auth, timeout=10)
        assert exc.value.code() == code
    model.assert_not_called()
    registry.Register.assert_not_called()
