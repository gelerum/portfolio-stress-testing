"""A real loopback gRPC round-trip for stateless compile/execute."""

import hashlib
import json
import grpc
import pytest
from simulation_engine.server import create_server

from test_engine import snapshot, specification

pb, rpc = grpc.protos_and_services("engine_rpc/v1/engine.proto")
TOKEN = "E" * 32
AUTH = (("authorization", f"Bearer {TOKEN}"),)


def test_compile_execute_replay_and_rejections():
    spec = json.dumps(specification()).encode()
    data = json.dumps(snapshot()).encode()
    server = create_server(TOKEN)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
            client = rpc.SimulationEngineStub(channel)
            with pytest.raises(grpc.RpcError) as denied:
                client.CompilePlan(pb.CompilePlanRequest(specification_yaml=spec), timeout=5)
            assert denied.value.code() == grpc.StatusCode.PERMISSION_DENIED
            compiled = client.CompilePlan(pb.CompilePlanRequest(specification_yaml=spec), metadata=AUTH, timeout=5)
            assert compiled.plan.sha256 == hashlib.sha256(spec).digest()
            assert compiled.requirements == []
            with pytest.raises(grpc.RpcError) as missing:
                client.ExecutePlan(pb.ExecutePlanRequest(plan=compiled.plan), metadata=AUTH, timeout=5)
            assert missing.value.code() == grpc.StatusCode.INVALID_ARGUMENT
            with pytest.raises(grpc.RpcError) as tampered:
                client.ExecutePlan(pb.ExecutePlanRequest(
                    plan=pb.Plan(specification_yaml=spec + b" ", sha256=compiled.plan.sha256),
                    snapshot_json=data), metadata=AUTH, timeout=5)
            assert tampered.value.code() == grpc.StatusCode.INVALID_ARGUMENT
            result = client.ExecutePlan(pb.ExecutePlanRequest(plan=compiled.plan, snapshot_json=data),
                                        metadata=AUTH, timeout=5)
            assert result.days[0].values["level"].number == 85
            assert result.specification_sha256 == hashlib.sha256(spec).hexdigest()
    finally:
        server.stop(grace=0).wait()

    # The returned plan contains everything needed on a different worker after a restart.
    replacement = create_server(TOKEN)
    port = replacement.add_insecure_port("127.0.0.1:0")
    replacement.start()
    try:
        with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
            replay = rpc.SimulationEngineStub(channel).ExecutePlan(
                pb.ExecutePlanRequest(plan=compiled.plan, snapshot_json=data), metadata=AUTH, timeout=5)
            assert replay == result
    finally:
        replacement.stop(grace=0).wait()
