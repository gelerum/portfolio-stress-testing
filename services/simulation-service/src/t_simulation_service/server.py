"""Internal Scenario Agent endpoint. The Engine itself receives only bytes."""

import hashlib
import hmac
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import grpc
from simulation_engine import SimulationError, simulate
from simulation_engine.documents import MAX_SNAPSHOT_BYTES, MAX_YAML_BYTES, _read_yaml, read_module

registry_pb, registry_rpc = grpc.protos_and_services("module_registry/v1/registry.proto")
pb, rpc = grpc.protos_and_services("simulation_service/v1/simulation.proto")
MAX_REQUEST = 9 * 1024 * 1024
MAX_RESPONSE = 16 * 1024 * 1024
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", re.ASCII)
TOKEN = re.compile(r"[A-Za-z0-9]{32,}", re.ASCII)


def _bearer(token):
    if not TOKEN.fullmatch(token):
        raise ValueError("configure an ASCII alphanumeric token of at least 32 characters")
    return f"Bearer {token}"


class SimulationService(rpc.SimulationServiceServicer):
    def __init__(self, registry, agent_token, coordinator_token):
        if agent_token == coordinator_token:
            raise ValueError("agent and coordinator tokens must differ")
        self.registry = registry
        self.agent_auth = _bearer(agent_token).encode("ascii")
        self.registry_metadata = (("authorization", _bearer(coordinator_token)),)

    def _resolve(self, ref, run_id, context):
        remaining = context.time_remaining()
        if remaining is not None and remaining <= 0:
            context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "run deadline exceeded")
        try:
            resolved = self.registry.Resolve(
                registry_pb.ResolveRequest(ref=ref, run_id=run_id),
                metadata=self.registry_metadata,
                timeout=min(3, remaining) if remaining is not None else 3,
            )
        except grpc.RpcError as exc:
            if exc.code() in (grpc.StatusCode.NOT_FOUND, grpc.StatusCode.FAILED_PRECONDITION):
                context.abort(grpc.StatusCode.FAILED_PRECONDITION, f"module {ref.id} unavailable for this run")
            context.abort(grpc.StatusCode.UNAVAILABLE, "cannot resolve modules from Registry")
        if resolved.ref != ref or hashlib.sha256(resolved.yaml).digest() != ref.sha256:
            context.abort(grpc.StatusCode.INTERNAL, "Registry returned a different module")
        try:
            document = read_module(resolved.yaml)
        except SimulationError:
            context.abort(grpc.StatusCode.INTERNAL, "Registry returned an invalid module")
        if (document.id, document.version) != (ref.id, ref.version):
            context.abort(grpc.StatusCode.INTERNAL, "Registry returned a mismatched module document")
        return document.definition.model_dump(mode="json", exclude_unset=True)

    def Run(self, request, context):
        auth = [value for key, value in context.invocation_metadata() if key == "authorization"]
        if (
            len(auth) != 1
            or not auth[0].isascii()
            or not hmac.compare_digest(auth[0].encode("ascii"), self.agent_auth)
        ):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Scenario Agent capability required")
        try:
            run_id = str(UUID(request.run_id))
        except ValueError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "run_id must be a UUID")
        names = {ref.id for ref in request.modules}
        if not 1 <= len(request.modules) <= 128 or len(names) != len(request.modules):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected 1..128 distinct module IDs")
        for ref in request.modules:
            if not NAME.fullmatch(ref.id) or not 1 <= ref.version <= 2_147_483_647 or len(ref.sha256) != 32:
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected exact module id, version and SHA-256")
        if not 0 < len(request.snapshot_json) <= MAX_SNAPSHOT_BYTES:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected a prepared snapshot within Engine limits")
        try:
            scenario = _read_yaml(request.scenario_yaml, "scenario")
        except SimulationError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, f"{exc.code}: {exc.location}")
        if not isinstance(scenario, dict) or "modules" in scenario:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "scenario must be a mapping without modules")
        scenario["modules"] = {}
        # Bound the assembled document before resolving/retaining more definitions.
        size = len(json.dumps(scenario, ensure_ascii=False, separators=(",", ":")).encode())
        for ref in request.modules:
            if not context.is_active():
                context.abort(grpc.StatusCode.CANCELLED, "run ended during resolution")
            definition = self._resolve(ref, run_id, context)
            scenario["modules"][ref.id] = definition
            size += len(json.dumps({ref.id: definition}, ensure_ascii=False, separators=(",", ":")).encode()) - 1
            if size > MAX_YAML_BYTES:
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "assembled specification exceeds Engine limit")
        if not context.is_active():
            context.abort(grpc.StatusCode.CANCELLED, "run ended before calculation")
        try:
            spec = json.dumps(scenario, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
            result = simulate(spec, request.snapshot_json)
        except SimulationError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, f"{exc.code}: {exc.location}")
        except ValueError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "scenario cannot be encoded")
        response = pb.RunResult(
            run_id=run_id,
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


def create_server(registry, agent_token, coordinator_token):
    service = SimulationService(registry, agent_token, coordinator_token)
    server = grpc.server(
        ThreadPoolExecutor(max_workers=2),
        maximum_concurrent_rpcs=2,
        options=(("grpc.max_receive_message_length", MAX_REQUEST), ("grpc.max_send_message_length", MAX_RESPONSE)),
    )
    rpc.add_SimulationServiceServicer_to_server(service, server)
    return server


def main():
    with grpc.insecure_channel(os.environ.get("REGISTRY_TARGET", "module-registry:50051")) as channel:
        server = create_server(
            registry_rpc.ModuleRegistryStub(channel),
            os.environ["SIMULATION_AGENT_TOKEN"],
            os.environ["REGISTRY_COORDINATOR_TOKEN"],
        )
        server.add_insecure_port(os.environ.get("SIMULATION_LISTEN", "0.0.0.0:50052"))
        server.start()
        logging.warning("Simulation Service is listening for internal Run calls")
        try:
            server.wait_for_termination()
        except KeyboardInterrupt:
            server.stop(grace=5).wait()


if __name__ == "__main__":
    main()
