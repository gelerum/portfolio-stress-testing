"""Build/review the experimental role in a disposable Registry, not the demo DB."""

import argparse
import base64
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[2]
SUITE = Path(__file__).with_name("suite.json")
POLICY = ROOT / "services/review-agent/scenarios/review-policy.json"
CATALOG = POLICY.with_name("event-catalog.json")
ROLE = "index_yield_response"

CLIENT = r'''
import base64, grpc, hashlib, json, os, uuid
pb, reg = grpc.protos_and_services('module_registry/v1/registry.proto')
bp, builder = grpc.protos_and_services('module_builder/v1/builder.proto')
rp, review = grpc.protos_and_services('review_agent/v1/review.proto')
def meta(key): return (('authorization', 'Bearer ' + os.environ[key]),)
def channel(which):
    ch = grpc.insecure_channel(os.environ[which] + ':50051')
    try:
        grpc.channel_ready_future(ch).result(timeout=45)
    except grpc.FutureTimeoutError:
        raise RuntimeError(f'unavailable historical qualification service: {which}') from None
    return ch
with channel('R') as rc, channel('B') as bc, channel('V') as vc:
    registry, build, reviewer = reg.ModuleRegistryStub(rc), builder.ModuleBuilderStub(bc), review.ReviewAgentStub(vc)
    run = str(uuid.UUID(os.environ['HISTORICAL_ORIGIN']))
    job = bp.BuildRequest(origin_run_id=run, module_id='index_yield_response', version=1,
        requirements='Emit exactly stressed_index_points (index_points) as starting_index_points (index_points) '
        'times (dimensionless literal 1 plus the product of index_yield_beta and yield_shock_ratio, both dimensionless). '
        'The three inputs are current fields. The shock is a LEVEL shift held constant by the caller, not an impulse. '
        'A zero driver means zero shift that day. No parameters, observed inputs, lags, contributions, or compounding. '
        'Caller bounds: index 1..10000000, beta -100..100, shock -.005..+.005.',
        outputs=['stressed_index_points'], scope={'fields': ['stressed_index_points', 'starting_index_points',
                                                            'index_yield_beta', 'yield_shock_ratio']})
    ref = build.Build(job, metadata=meta('BUILDER_WORKFLOW_TOKEN'), timeout=250)
    verdict = reviewer.Review(rp.ReviewRequest(ref=ref), metadata=meta('REVIEW_WORKFLOW_TOKEN'), timeout=150)
    if verdict.outcome != pb.PASSED:
        print(json.dumps({'status': 'REVIEW_FAILED', 'reason': verdict.reason[:600]}))
        raise SystemExit(2)
    def resolve(run_id):
        return registry.Resolve(pb.ResolveRequest(ref=ref, run_id=run_id), metadata=meta('REGISTRY_COORDINATOR_TOKEN'), timeout=8)
    version = resolve(run)
    assert version.status == pb.AUTO_VERIFIED and version.ref == ref
    assert hashlib.sha256(version.yaml).digest() == ref.sha256
    try:
        resolve(str(uuid.uuid4()))
    except grpc.RpcError as exc:
        assert exc.code() == grpc.StatusCode.FAILED_PRECONDITION
    else:
        raise AssertionError('AUTO_VERIFIED module admitted for another UUID')
    print(json.dumps({'id': ref.id, 'version': ref.version, 'sha256': ref.sha256.hex(),
                      'yaml': base64.b64encode(version.yaml).decode(), 'status': 'AUTO_VERIFIED', 'origin_run_id': run,
                      'other_run': 'FAILED_PRECONDITION', 'independent_review_passed': True,
                      'review_receipt_present': bool(verdict.review_id)}))
'''


def docker(*args, env=None, **options):
    return subprocess.run(["docker", *args], env={**os.environ, **(env or {})}, check=True, **options)


def model(container, name):
    raw = docker("inspect", "-f", "{{json .Config.Env}}", container, capture_output=True, text=True).stdout
    return next(row.split("=", 1)[1] for row in json.loads(raw) if row.startswith(name + "="))


def write_review_context(context):
    policy = json.loads(POLICY.read_bytes())
    policy["modules"][ROLE] = [{"id": ROLE, "version": 1}]
    scenarios = context / "scenarios"
    shutil.copytree(POLICY.parent, scenarios)
    (scenarios / "review-policy.json").write_text(json.dumps(policy))
    suite_path = scenarios / "index-yield-response/v1/suite.json"
    suite_path.parent.mkdir(parents=True, exist_ok=True)
    suite_path.write_bytes(SUITE.read_bytes())
    easing = json.loads(SUITE.read_bytes())
    easing["id"] = "index_yield_response_disinflation"
    easing["target"] = ROLE
    easing["test_drivers"]["yield_shock_ratio"]["stress"] = -0.005
    easing["cases"] = [{"name": "disinflation_lowers_yields", "field": "stressed_index_points",
                        "expected": {"series": {"2025-03-01": 10000, "2025-03-02": 10200}}}]
    easing_path = scenarios / "index-yield-response-disinflation/v1/suite.json"
    easing_path.parent.mkdir(parents=True, exist_ok=True)
    easing_path.write_text(json.dumps(easing))
    catalog = json.loads(CATALOG.read_bytes())
    catalog["roles"][ROLE] = ROLE
    catalog["modules"][ROLE] = ROLE
    for event_id, title, suite_id in (
        ("unexpected-fed-tightening", "Synthetic surprise Fed tightening", ROLE),
        ("disinflation-yield-decline", "Synthetic disinflation and lower yields", easing["id"]),
    ):
        catalog["scenarios"][event_id] = {"kind": "offline", "title": title, "channels": {
            "discount_rates": {"description": "Yield repricing affects index valuation.",
                               "roles": {ROLE: [{"id": suite_id, "version": 1}]}}}}
    (scenarios / "event-catalog.json").write_text(json.dumps(catalog))
    (context / "Dockerfile").write_text("FROM ts-mvp-semantic-review-agent:local\n"
        "USER root\n"
        "RUN rm -rf /app/services/review-agent/scenarios\n"
        "COPY --chown=reviewer scenarios/ /app/services/review-agent/scenarios/\n"
        "USER reviewer\n")


def run(output, *, origin_run_id=None):
    origin_run_id = str(UUID(origin_run_id)) if origin_run_id else str(uuid4())
    prefix = f"ts-fed-{secrets.token_hex(4)}"
    net, db, reg, builder, review = [f"{prefix}-{part}" for part in ("net", "db", "reg", "builder", "review")]
    image = f"{prefix}-review:local"
    tokens = {name: secrets.token_hex(24) for name in (
        "REGISTRY_BUILDER_TOKEN", "REGISTRY_REVIEWER_TOKEN", "REGISTRY_DEVELOPER_TOKEN", "REGISTRY_COORDINATOR_TOKEN",
        "BUILDER_WORKFLOW_TOKEN", "REVIEW_WORKFLOW_TOKEN",
    )}
    db_env = {"POSTGRES_DB": "fed_test", "POSTGRES_USER": "fed", "POSTGRES_PASSWORD": secrets.token_hex(24)}

    def launch(name, tag, env, *options):
        docker("run", "-d", "--name", name, "--network", net, *options,
               *(item for key in env for item in ("-e", key)), tag, env=env, stdout=subprocess.DEVNULL)

    try:
        with tempfile.TemporaryDirectory() as path:
            write_review_context(Path(path))
            docker("build", "--network", "host", "-t", image, path, stdout=subprocess.DEVNULL)
        docker("network", "create", net, stdout=subprocess.DEVNULL)
        launch(db, "postgres:17", db_env, "--tmpfs", "/var/lib/postgresql/data:rw")
        for _ in range(40):
            check = subprocess.run(["docker", "exec", db, "pg_isready", "-q", "-U", "fed", "-d", "fed_test"],
                                   check=False)
            if check.returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("temporary PostgreSQL not ready")
        launch(reg, "ts-mvp-semantic-module-registry:local", {**db_env, "REGISTRY_DB_HOST": db,
               **{k: v for k, v in tokens.items() if k.startswith("REGISTRY_")}})
        common = {"REGISTRY_TARGET": reg + ":50051", "LLM_BASE_URL": "http://llm-gateway:8080/v1"}
        launch(builder, "ts-mvp-semantic-module-builder:local", {**common,
               "BUILDER_MODEL": model("t-simulation-module-builder-1", "BUILDER_MODEL"),
               **{k: tokens[k] for k in ("BUILDER_WORKFLOW_TOKEN", "REGISTRY_BUILDER_TOKEN")}})
        launch(review, image, {**common, "REVIEW_MODEL": model("t-simulation-review-agent-1", "REVIEW_MODEL"),
               **{k: tokens[k] for k in ("REVIEW_WORKFLOW_TOKEN", "REGISTRY_REVIEWER_TOKEN")}})
        for service in (builder, review):
            docker("network", "connect", "t-simulation_default", service)
        access = {"R": reg, "B": builder, "V": review, "HISTORICAL_ORIGIN": origin_run_id,
                  **{k: tokens[k] for k in ("REGISTRY_COORDINATOR_TOKEN", "BUILDER_WORKFLOW_TOKEN", "REVIEW_WORKFLOW_TOKEN")}}
        result = docker("run", "--rm", "-i", "--network", net, "--entrypoint", ".venv/bin/python",
                        *(item for key in access for item in ("-e", key)), "ts-mvp-semantic-scenario-agent:local", "-",
                        env=access, input=CLIENT, capture_output=True, text=True)
        evidence = json.loads(result.stdout)
        output.mkdir(parents=True, exist_ok=True)
        (output / "module.yaml").write_bytes(base64.b64decode(evidence.pop("yaml"), validate=True))
        (output / "admission.json").write_text(json.dumps(evidence, indent=2) + "\n")
        print("Independent review and run-scoped Registry admission passed")
    finally:
        for args in (("rm", "-f", builder, review, reg, db), ("network", "rm", net), ("image", "rm", image)):
            subprocess.run(["docker", *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    try:
        run(parser.parse_args().output)
    except subprocess.CalledProcessError as exc:
        # Avoid dumping process environment, model prompts, review IDs or credentials.
        if exc.returncode == 2 and exc.stdout:
            verdict = json.loads(exc.stdout)
            if verdict.get("status") == "REVIEW_FAILED":
                print("independent review rejected candidate:", verdict["reason"][:600])
        elif exc.stderr:
            print("stage failed:", exc.stderr.splitlines()[-1][:280])
        else:
            print("stage command exited:", exc.returncode)
        raise SystemExit(1) from None
