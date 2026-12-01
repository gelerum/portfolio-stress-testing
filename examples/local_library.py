"""Use the local Compose services to register, review, approve or resolve an exact base module."""
import argparse
import base64
import hashlib
import inspect
import json
from pathlib import Path
import subprocess
from uuid import NAMESPACE_URL, uuid4, uuid5


ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "services/module-registry/modules/base"
ORIGIN = str(uuid5(NAMESPACE_URL, "t-simulation/local-base-admission-v1"))


def local_rpc(service, payload):
    source = inspect.getsource(container_rpc) + "\ncontainer_rpc(" + repr(payload) + ")\n"
    subprocess.run(["docker", "compose", "exec", "-T", service, ".venv/bin/python", "-"],
                   input=source.encode(), cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["register", "review", "approve", "resolve"])
    parser.add_argument("module")
    parser.add_argument("--review-id", help="passed review of this exact module version")
    args = parser.parse_args()
    if args.action == "approve" and not args.review_id:
        parser.error("approve requires --review-id")
    entries = json.loads((BASE / "catalog.json").read_bytes())["modules"]
    entry = next((row for row in entries if row["id"] == args.module), None)
    if entry is None:
        parser.error("unknown module ID")
    payload = {key: entry[key] for key in ("id", "version", "sha256", "suite_id", "suite_version", "requirements")}
    payload.update(action=args.action, review_id=args.review_id, origin_run_id=ORIGIN, run_id=str(uuid4()))
    if args.action == "register":
        raw = (BASE / f"{entry['id']}.v{entry['version']}.yaml").read_bytes()
        if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError("catalog and local file have different digests")
        payload["yaml"] = base64.b64encode(raw).decode("ascii")
    local_rpc("review-agent" if args.action == "review" else "module-registry", payload)


def container_rpc(request):
    import base64
    import hashlib
    import json
    import os

    import grpc


    def metadata(key):
        return (("authorization", "Bearer " + os.environ[key]),)


    pb, rpc = grpc.protos_and_services("module_registry/v1/registry.proto")
    ref = pb.ModuleRef(id=request["id"], version=request["version"], sha256=bytes.fromhex(request["sha256"]))
    action = request["action"]
    if action == "review":
        review_pb, review_rpc = grpc.protos_and_services("review_agent/v1/review.proto")
        with grpc.insecure_channel("review-agent:50051") as channel:
            result = review_rpc.ReviewAgentStub(channel).Review(review_pb.ReviewRequest(
                ref=ref, suite_id=request["suite_id"], suite_version=request["suite_version"],
                requirements=request["requirements"]), metadata=metadata("REVIEW_WORKFLOW_TOKEN"), timeout=155)
        print(json.dumps({"outcome": pb.ReviewOutcome.Name(result.outcome), "review_id": result.review_id,
                          "reason": result.reason}, ensure_ascii=False))
        raise SystemExit(0 if result.outcome == pb.PASSED else 1)

    with grpc.insecure_channel("module-registry:50051") as channel:
        registry = rpc.ModuleRegistryStub(channel)
        if action == "register":
            result = registry.Register(pb.RegisterRequest(yaml=base64.b64decode(request["yaml"]),
                origin_run_id=request["origin_run_id"]), metadata=metadata("REGISTRY_BUILDER_TOKEN"), timeout=15)
        elif action == "approve":
            result = registry.Approve(pb.ApproveRequest(ref=ref, review_id=request["review_id"]),
                                      metadata=metadata("REGISTRY_DEVELOPER_TOKEN"), timeout=15)
        else:
            result = registry.Resolve(pb.ResolveRequest(ref=ref, run_id=request["run_id"]),
                                      metadata=metadata("REGISTRY_COORDINATOR_TOKEN"), timeout=15)
    if result.ref != ref or hashlib.sha256(result.yaml).digest() != ref.sha256:
        raise ValueError("registry returned another module")
    print(json.dumps({"id": ref.id, "version": ref.version, "sha256": ref.sha256.hex(),
                      "status": pb.Status.Name(result.status)}))


if __name__ == "__main__":
    main()
