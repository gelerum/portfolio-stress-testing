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
from calculate_risk import calculate_risk
from simulation_engine import SimulationError
from simulation_engine.documents import MAX_SNAPSHOT_BYTES, MAX_YAML_BYTES, _read_yaml, read_module
from . import report_store
from .result_delivery import MAX_REPORT_BYTES

registry_pb, registry_rpc = grpc.protos_and_services("module_registry/v1/registry.proto")
engine_pb, engine_rpc = grpc.protos_and_services("engine_rpc/v1/engine.proto")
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
    def __init__(self, registry, engine, agent_token, coordinator_token, engine_token):
        if len({agent_token, coordinator_token, engine_token}) != 3:
            raise ValueError("agent, coordinator and engine tokens must differ")
        self.registry = registry
        self.engine = engine
        self.agent_auth = _bearer(agent_token).encode("ascii")
        self.registry_metadata = (("authorization", _bearer(coordinator_token)),)
        self.engine_metadata = (("authorization", _bearer(engine_token)),)

    def _engine_call(self, method, request, context):
        remaining = context.time_remaining()
        if remaining is not None and remaining <= 0:
            context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "run deadline exceeded")
        try:
            return method(request, metadata=self.engine_metadata,
                          timeout=min(30, remaining) if remaining is not None else 30)
        except grpc.RpcError as exc:
            if exc.code() == grpc.StatusCode.INVALID_ARGUMENT:
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, exc.details() or "invalid Engine input")
            if exc.code() == grpc.StatusCode.DEADLINE_EXCEEDED:
                context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "Engine deadline exceeded")
            if exc.code() == grpc.StatusCode.RESOURCE_EXHAUSTED:
                context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "Engine result exceeds RPC limit")
            context.abort(grpc.StatusCode.UNAVAILABLE, "Simulation Engine unavailable")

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

    def authorize(self, context):
        auth = [value for key, value in context.invocation_metadata() if key == "authorization"]
        if (
            len(auth) != 1
            or not auth[0].isascii()
            or not hmac.compare_digest(auth[0].encode("ascii"), self.agent_auth)
        ):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Scenario Agent capability required")

    def Run(self, request, context):
        self.authorize(context)
        if request.ByteSize() > MAX_REQUEST:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "simulation request exceeds RPC limit")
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
            compiled = self._engine_call(self.engine.CompilePlan,
                                         engine_pb.CompilePlanRequest(specification_yaml=spec), context)
            if (compiled.plan.specification_yaml != spec
                    or compiled.plan.sha256 != hashlib.sha256(spec).digest()):
                context.abort(grpc.StatusCode.INTERNAL, "Engine returned a different plan")
            result = self._engine_call(self.engine.ExecutePlan, engine_pb.ExecutePlanRequest(
                plan=compiled.plan, snapshot_json=request.snapshot_json), context)
            if (result.specification_sha256 != hashlib.sha256(spec).hexdigest()
                    or result.snapshot_sha256 != hashlib.sha256(request.snapshot_json).hexdigest()):
                context.abort(grpc.StatusCode.INTERNAL, "Engine returned mismatched input digests")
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
                if value.WhichOneof("value") == "boolean":
                    day.values[name].boolean = value.boolean
                elif value.WhichOneof("value") == "number":
                    day.values[name].number = value.number
                else:
                    context.abort(grpc.StatusCode.INTERNAL, "Engine returned an empty value")
        starting = scenario.get("initial", {}).get("portfolio_rub")
        valuations = [day.values["portfolio_rub"].number for day in result.days
                      if "portfolio_rub" in day.values and day.values["portfolio_rub"].WhichOneof("value") == "number"]
        if isinstance(starting, list) and len(starting) == 1 and len(valuations) == len(result.days):
            try:
                response.worst_loss_from_initial = calculate_risk(starting[0], valuations)
            except (TypeError, ValueError):
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid portfolio risk inputs")
        if response.ByteSize() > MAX_RESPONSE:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "simulation result exceeds RPC limit")
        return response


def create_server(registry, engine, agent_token, coordinator_token, engine_token, store=None):
    service = SimulationService(registry, engine, agent_token, coordinator_token, engine_token)
    server = grpc.server(
        ThreadPoolExecutor(max_workers=2),
        maximum_concurrent_rpcs=2,
        options=(("grpc.max_receive_message_length", MAX_REPORT_BYTES),
                 ("grpc.max_send_message_length", MAX_REPORT_BYTES)),
    )
    rpc.add_SimulationServiceServicer_to_server(service, server)
    if store is not None:
        report_store.rpc.add_ReportStoreServicer_to_server(report_store.ReportService(store, service.authorize), server)
    return server


def main():
    store = report_store.ReportStore(os.environ["POSTGRES_PASSWORD"])
    store.initialize()
    with (grpc.insecure_channel(os.environ.get("REGISTRY_TARGET", "module-registry:50051")) as registry_channel,
          grpc.insecure_channel(os.environ.get("ENGINE_TARGET", "simulation-engine:50054")) as engine_channel):
        server = create_server(
            registry_rpc.ModuleRegistryStub(registry_channel),
            engine_rpc.SimulationEngineStub(engine_channel),
            os.environ["SIMULATION_AGENT_TOKEN"],
            os.environ["REGISTRY_COORDINATOR_TOKEN"],
            os.environ["ENGINE_SERVICE_TOKEN"],
            store=store,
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
