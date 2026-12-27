import hashlib
import hmac
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError, URLError
from uuid import UUID

import grpc
from simulation_engine import SimulationError
from simulation_engine.documents import read_module

from .gateway import Gateway, InvalidDraft

pb, rpc = grpc.protos_and_services("module_builder/v1/builder.proto")
registry_pb, registry_rpc = grpc.protos_and_services("module_registry/v1/registry.proto")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
EXAMPLE = Path(__file__).resolve().parents[3] / "module-registry/modules/base/oil_supply.v1.yaml"


def bearer(token):
    if not re.fullmatch(r"[A-Za-z0-9]{32,}", token):
        raise ValueError("expected an ASCII alphanumeric token of at least 32 characters")
    return f"Bearer {token}"


def task_for(request):
    run_id = str(UUID(request.origin_run_id))
    if not NAME.fullmatch(request.module_id) or not 1 <= request.version <= 2_147_483_647:
        raise ValueError("invalid module id or version")
    if not request.requirements.strip() or len(request.requirements.encode()) > 16_384:
        raise ValueError("expected requirements of 1..16384 bytes")
    if not request.outputs and not request.contributions:
        raise ValueError("expected at least one output or contribution")
    for names in (request.outputs, request.contributions):
        if len(names) > 64 or len(set(names)) != len(names) or any(not NAME.fullmatch(n) for n in names):
            raise ValueError("invalid or duplicate field name")
    task = {"id": request.module_id, "version": request.version, "requirements": request.requirements,
            "outputs": list(request.outputs), "contributions": list(request.contributions)}
    if request.HasField("scope"):
        fields = set(request.scope.fields)
        observed = request.scope.observed
        if (len(fields) != len(request.scope.fields) or not 1 <= len(fields) <= 256 or len(observed) > 128
                or any(not NAME.fullmatch(name) for name in fields | observed.keys())
                or not (set(request.outputs) | set(request.contributions)) <= fields
                or any(not NAME.fullmatch(item.dataset) or item.kind not in ("number", "bool")
                       or not 1 <= len(item.unit) <= 96 or (item.kind == "bool" and item.unit != "1")
                       for item in observed.values())):
            raise ValueError("invalid scenario scope")
        task["scenario_scope"] = {"fields": sorted(fields), "observed": {
            key: {"dataset": item.dataset, "kind": item.kind, "unit": item.unit}
            for key, item in observed.items()}}
    if request.HasField("review_feedback"):
        feedback = request.review_feedback
        ref = feedback.rejected_ref
        if (ref.id != request.module_id or not 1 <= ref.version <= 2_147_483_647 or ref.version == request.version
                or len(ref.sha256) != 32 or not 1 <= len(feedback.review_id) <= 128
                or not feedback.review_id.isprintable() or not feedback.review_id.strip()
                or not 1 <= len(feedback.hint) <= 1000 or not feedback.hint.isprintable() or not feedback.hint.strip()):
            raise ValueError("invalid review feedback")
        task["review_feedback"] = {"rejected_version": ref.version, "rejected_sha256": ref.sha256.hex(),
                                   "review_id": feedback.review_id, "hint": feedback.hint}
    return run_id, task


def check_scope(definition, scope):
    fields = set(scope["fields"])
    observed = scope["observed"]
    inputs = definition.get("inputs") or {}
    for name, binding in inputs.items():
        if observed.get(name) != binding:
            raise InvalidDraft(f"input {name} differs from its declared scenario binding")
    pending = [definition]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            operation = node.get("op")
            if operation in ("current", "lag") and node["name"] not in fields:
                raise InvalidDraft(f"field {node['name']} is outside the scenario scope")
            if operation == "observed" and node["name"] not in inputs:
                raise InvalidDraft(f"observed input {node['name']} is not declared in the module")
            if operation == "linear_regression":
                for series in (node["target"], *node["features"]):
                    if series.get("observed") is not None and series["observed"] not in inputs:
                        raise InvalidDraft(f"training input {series['observed']} is not declared in the module")
                    if series.get("simulated") is not None and series["simulated"] not in fields:
                        raise InvalidDraft(f"training field {series['simulated']} is outside the scenario scope")
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)


def timeout_for(context, limit):
    if not context.is_active():
        context.abort(grpc.StatusCode.CANCELLED, "build cancelled")
    remaining = context.time_remaining()
    if remaining is not None and remaining <= 0:
        context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "build deadline exceeded")
    return min(limit, remaining) if remaining is not None else limit


class Builder(rpc.ModuleBuilderServicer):
    def __init__(self, gateway, registry, workflow_token, registry_token):
        if workflow_token == registry_token:
            raise ValueError("configure distinct workflow and Registry tokens")
        self.gateway = gateway
        self.registry = registry
        self.auth = bearer(workflow_token).encode()
        self.metadata = (("authorization", bearer(registry_token)),)

    def Build(self, request, context):
        auth = [v for k, v in context.invocation_metadata() if k == "authorization"]
        if len(auth) != 1 or not hmac.compare_digest(auth[0].encode(), self.auth):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "workflow capability required")
        try:
            run_id, task = task_for(request)
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))

        feedback = ""
        for _ in range(2):
            try:
                raw = self.gateway.generate(task, feedback, timeout_for(context, 125))
                doc = read_module(raw)
                if (doc.id, doc.version) != (request.module_id, request.version):
                    raise InvalidDraft("module id or version differs from request")
                if set(doc.definition.outputs) != set(request.outputs):
                    raise InvalidDraft("output names differ from request")
                if set(doc.definition.contributions) != set(request.contributions):
                    raise InvalidDraft("contribution names differ from request")
                if "scenario_scope" in task:
                    check_scope(doc.definition.model_dump(mode="json", exclude_unset=True), task["scenario_scope"])
                break
            except (InvalidDraft, SimulationError) as exc:
                feedback = str(exc)[:512]
            except HTTPError as exc:
                code = {429: grpc.StatusCode.RESOURCE_EXHAUSTED, 504: grpc.StatusCode.DEADLINE_EXCEEDED}
                context.abort(code.get(exc.code, grpc.StatusCode.UNAVAILABLE), f"LLM Gateway HTTP {exc.code}")
            except TimeoutError:
                context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "LLM Gateway timed out")
            except (URLError, OSError):
                context.abort(grpc.StatusCode.UNAVAILABLE, "LLM Gateway unavailable")
        else:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "invalid generated draft: " + feedback)

        try:
            version = self.registry.Register(
                registry_pb.RegisterRequest(yaml=raw, origin_run_id=run_id),
                metadata=self.metadata, timeout=timeout_for(context, 5),
            )
        except grpc.RpcError as exc:
            context.abort(exc.code(), "Module Registry rejected registration: " + exc.code().name)
        expected = registry_pb.ModuleRef(id=doc.id, version=doc.version, sha256=hashlib.sha256(raw).digest())
        if version.ref != expected:
            context.abort(grpc.StatusCode.DATA_LOSS, "registered reference differs from submitted draft")
        return version.ref


def main():
    gateway = Gateway(os.getenv("LLM_BASE_URL", "http://llm-gateway:8080/v1"),
                      os.environ["BUILDER_MODEL"], EXAMPLE.read_text(encoding="utf-8"))
    with grpc.insecure_channel(os.getenv("REGISTRY_TARGET", "module-registry:50051")) as channel:
        builder = Builder(gateway, registry_rpc.ModuleRegistryStub(channel),
                          os.environ["BUILDER_WORKFLOW_TOKEN"], os.environ["REGISTRY_BUILDER_TOKEN"])
        server = grpc.server(ThreadPoolExecutor(max_workers=2), maximum_concurrent_rpcs=2,
                             options=(("grpc.max_receive_message_length", 32_768),))
        rpc.add_ModuleBuilderServicer_to_server(builder, server)
        server.add_insecure_port("0.0.0.0:50051")
        server.start()
        server.wait_for_termination()


if __name__ == "__main__":
    main()
