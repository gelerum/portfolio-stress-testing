"""Stateless internal gRPC transport for the offline simulation interpreter."""

import hashlib
import hmac
import os
from concurrent.futures import ThreadPoolExecutor

import grpc

from . import SimulationError, simulate
from .compiler import compile_model
from .documents import MAX_SNAPSHOT_BYTES, MAX_YAML_BYTES, read_spec
from .runner import _check_work

pb, rpc = grpc.protos_and_services("engine_rpc/v1/engine.proto")
MAX_REQUEST = 9 * 1024 * 1024
MAX_RESPONSE = 16 * 1024 * 1024


class EngineService(rpc.SimulationEngineServicer):
    def __init__(self, token: str):
        if len(token) < 32 or not token.isascii() or not token.isalnum():
            raise ValueError("configure ENGINE_SERVICE_TOKEN (32+ ASCII letters/digits)")
        self.token = f"Bearer {token}".encode("ascii")

    def _authorize(self, context):
        values = [value for key, value in context.invocation_metadata() if key == "authorization"]
        if len(values) != 1 or not values[0].isascii() or not hmac.compare_digest(
            values[0].encode("ascii"), self.token
        ):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Simulation Service capability required")

    def CompilePlan(self, request, context):
        self._authorize(context)
        try:
            model = compile_model(read_spec(request.specification_yaml))
            _check_work(model)
        except SimulationError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, f"{exc.code}: {exc.location}")
        plan = pb.Plan(specification_yaml=request.specification_yaml,
                       sha256=hashlib.sha256(request.specification_yaml).digest())
        response = pb.CompilePlanResult(plan=plan)
        lags = {}
        for alias, lag in sorted(model.observed_reads):
            lags.setdefault(alias, []).append(lag)
        for alias, field in sorted(model.spec.observed.items()):
            response.requirements.add(alias=alias, dataset=model.datasets.get(alias, ""),
                                      unit=field.unit, lags=lags.get(alias, ()))
        return response

    def ExecutePlan(self, request, context):
        self._authorize(context)
        plan = request.plan
        if not 0 < len(plan.specification_yaml) <= MAX_YAML_BYTES or len(plan.sha256) != 32 or not hmac.compare_digest(
            hashlib.sha256(plan.specification_yaml).digest(), plan.sha256
        ):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "plan digest mismatch")
        if not 0 < len(request.snapshot_json) <= MAX_SNAPSHOT_BYTES:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "missing or oversized snapshot")
        try:
            # Recompile from exact bytes so plans survive a restart and no mutable plan store is required.
            result = simulate(plan.specification_yaml, request.snapshot_json)
        except SimulationError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, f"{exc.code}: {exc.location}")
        response = pb.ExecutePlanResult(
            specification_sha256=result.specification_sha256,
            snapshot_sha256=result.snapshot_sha256,
        )
        for record in result.days:
            day = response.days.add(day=record.day)
            for name, value in record.values.items():
                if isinstance(value, bool):
                    day.values[name].boolean = value
                else:
                    day.values[name].number = value
        if response.ByteSize() > MAX_RESPONSE:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "simulation result exceeds RPC limit")
        return response


def create_server(token: str):
    service = EngineService(token)
    server = grpc.server(
        ThreadPoolExecutor(max_workers=2), maximum_concurrent_rpcs=2,
        options=(("grpc.max_receive_message_length", MAX_REQUEST),
                 ("grpc.max_send_message_length", MAX_RESPONSE)),
    )
    rpc.add_SimulationEngineServicer_to_server(service, server)
    return server


def main():
    server = create_server(os.environ["ENGINE_SERVICE_TOKEN"])
    server.add_insecure_port(os.environ.get("ENGINE_LISTEN", "0.0.0.0:50054"))
    server.start()
    try:
        server.wait_for_termination()
    except KeyboardInterrupt:
        server.stop(grace=5).wait()


if __name__ == "__main__":
    main()
