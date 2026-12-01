"""Run the block 01 -> 05 integration example inside the Compose network."""
import hashlib
import json
import os
from time import time
from uuid import uuid4

import grpc

build_pb, build_rpc = grpc.protos_and_services("module_builder/v1/builder.proto")
review_pb, review_rpc = grpc.protos_and_services("review_agent/v1/review.proto")
registry_pb, registry_rpc = grpc.protos_and_services("module_registry/v1/registry.proto")


def auth(variable):
    return (("authorization", "Bearer " + os.environ[variable]),)


def run_example():
    run_id = uuid4()
    # Keep the policy-owned role ID; allocate a new version on each distinct second since 2020-01-01.
    task = build_pb.BuildRequest(
        origin_run_id=str(run_id), module_id="transit", version=int(time()) - 1_577_836_800,
        outputs=["transit_flow"],
        requirements="The only output transit_flow (number, million_bbl/day) is zero when bool driver closed "
        "is true. The scenario has exactly one observed field, whose identifier is 'flow'. "
        "Declare definition.inputs.flow with dataset eia.hormuz_oil_flow, kind number, unit million_bbl/day. "
        "When open, read that exact alias (op observed, name flow, days 1). No contributions.",
    )
    with grpc.insecure_channel("module-builder:50051") as ch:
        ref = build_rpc.ModuleBuilderStub(ch).Build(task, metadata=auth("BUILDER_WORKFLOW_TOKEN"), timeout=270)
    with grpc.insecure_channel("review-agent:50051") as ch:
        review = review_rpc.ReviewAgentStub(ch).Review(
            review_pb.ReviewRequest(ref=ref),
            metadata=auth("REVIEW_WORKFLOW_TOKEN"), timeout=155)
    if review.outcome != registry_pb.PASSED:
        raise RuntimeError(f"Review {review.review_id}: {review.reason}")
    with grpc.insecure_channel("module-registry:50051") as ch:
        version = registry_rpc.ModuleRegistryStub(ch).Resolve(
            registry_pb.ResolveRequest(ref=ref, run_id=task.origin_run_id),
            metadata=auth("REGISTRY_COORDINATOR_TOKEN"), timeout=10)
    if version.ref != ref or hashlib.sha256(version.yaml).digest() != ref.sha256:
        raise RuntimeError("resolved bytes do not match the built module")
    return {"run_id": str(run_id), "id": ref.id, "version": ref.version, "sha256": ref.sha256.hex(),
            "review_id": review.review_id, "status": registry_pb.Status.Name(version.status)}


if __name__ == "__main__":
    print(json.dumps(run_example(), indent=2))
