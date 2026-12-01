"""Simulation Service -> Engine real gRPC boundary with a pinned fake Registry."""

import hashlib
import json
from uuid import uuid4

import grpc

from simulation_engine.server import create_server as create_engine
from t_simulation_service.server import create_server as create_simulation

registry_pb, _ = grpc.protos_and_services("module_registry/v1/registry.proto")
service_pb, service_rpc = grpc.protos_and_services("simulation_service/v1/simulation.proto")
engine_pb, engine_rpc = grpc.protos_and_services("engine_rpc/v1/engine.proto")
AGENT, REGISTRY, ENGINE = "A" * 32, "R" * 32, "E" * 32


def test_run_across_services_with_internal_risk():
    definition = {"inputs": {}, "outputs": {"portfolio_rub": {"op": "add", "args": [
        {"op": "current", "name": "base"}, {"op": "multiply", "args": [
            {"op": "literal", "value": 0}, {"op": "lag", "name": "portfolio_rub", "days": 1}]}]}}}
    yaml = json.dumps({"schema_version": "1", "id": "valuation", "version": 1,
                       "definition": definition}).encode()
    ref = registry_pb.ModuleRef(id="valuation", version=1, sha256=hashlib.sha256(yaml).digest())

    class Registry:
        def Resolve(self, request, **kwargs):
            assert request.ref == ref
            assert kwargs["metadata"] == (("authorization", f"Bearer {REGISTRY}"),)
            return registry_pb.ModuleVersion(ref=ref, yaml=yaml)

    scenario = {"schema_version": "1", "timeline": {"start": "2026-01-10", "end": "2026-01-11"},
                "fields": {"base": {"kind": "number", "unit": "RUB"},
                           "portfolio_rub": {"kind": "number", "unit": "RUB"}},
                "drivers": {"base": {"default": 100, "periods": [{"start": "2026-01-11",
                                                              "end": "2026-01-11", "value": 90}]}},
                "initial": {"portfolio_rub": [100]}}
    snapshot = {"schema_version": "1", "version": "test", "cutoff": "2026-01-10T00:00:00Z",
                "series": {}}
    engine = create_engine(ENGINE)
    eport = engine.add_insecure_port("127.0.0.1:0")
    engine.start()
    try:
        with grpc.insecure_channel(f"127.0.0.1:{eport}") as echannel:
            service = create_simulation(Registry(), engine_rpc.SimulationEngineStub(echannel),
                                        AGENT, REGISTRY, ENGINE)
            sport = service.add_insecure_port("127.0.0.1:0")
            service.start()
            try:
                with grpc.insecure_channel(f"127.0.0.1:{sport}") as channel:
                    client = service_rpc.SimulationServiceStub(channel)
                    request = service_pb.RunRequest(
                        run_id=str(uuid4()), scenario_yaml=json.dumps(scenario).encode(),
                        modules=[ref], snapshot_json=json.dumps(snapshot).encode())
                    result = client.Run(request, metadata=(("authorization", f"Bearer {AGENT}"),), timeout=5)
                    assert [day.values["portfolio_rub"].number for day in result.days] == [100, 90]
                    assert result.HasField("worst_loss_from_initial")
                    assert abs(result.worst_loss_from_initial - 0.1) < 1e-12
                    try:
                        client.Run(request, timeout=5)
                    except grpc.RpcError as error:
                        assert error.code() == grpc.StatusCode.PERMISSION_DENIED
                    else:
                        raise AssertionError("missing agent capability was accepted")
            finally:
                service.stop(grace=0).wait()
    finally:
        engine.stop(grace=0).wait()
