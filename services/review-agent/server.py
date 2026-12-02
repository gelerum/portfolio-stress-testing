import hashlib
import hmac
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError

import grpc
from simulation_engine.documents import read_module

from review_policy import POLICY_SHA256, REVIEW_POLICY
from price_level_policy import ROLE as PRICE_LEVEL_ROLE, suite_for
from scenario_runner import load_suite, run_suite, run_suite_bytes, value_matches
from semantic_review import InvalidVerdict, assess

pb, rpc = grpc.protos_and_services("review_agent/v1/review.proto")
registry_pb, registry_rpc = grpc.protos_and_services("module_registry/v1/registry.proto")


def remaining(context, limit):
    if not context.is_active():
        context.abort(grpc.StatusCode.CANCELLED, "review cancelled")
    seconds = context.time_remaining()
    return min(seconds, limit) if seconds is not None else limit


def failure_reason(cases):
    case = next(c for c in cases if not c["passed"])
    expected, actual = case["expected"], case["actual"]
    if "series" in expected and "series" in actual:
        for day in sorted(expected["series"].keys() | actual["series"].keys()):
            want, got = expected["series"].get(day), actual["series"].get(day)
            matched = got == want if case.get("exact") else value_matches(got, want)
            if not matched:
                return f'{case["name"]}, {day}: ожидалось {want}, получено {got}'
    return f'{case["name"]}: ожидалось {expected}, получено {actual}'


class Reviewer(rpc.ReviewAgentServicer):
    def __init__(self, registry, workflow_token, reviewer_token, url, model):
        if workflow_token == reviewer_token or not all(
            re.fullmatch(r"[A-Za-z0-9]{32,}", token) for token in (workflow_token, reviewer_token)
        ):
            raise ValueError("configure two distinct tokens of at least 32 ASCII letters or digits")
        if not model.strip():
            raise ValueError("configure REVIEW_MODEL")
        self.registry = registry
        self.workflow_auth = ("Bearer " + workflow_token).encode()
        self.metadata = (("authorization", "Bearer " + reviewer_token),)
        self.url, self.model = url, model

    def registry_call(self, method, request, context):
        try:
            return method(request, metadata=self.metadata, timeout=remaining(context, 10))
        except grpc.RpcError as exc:
            context.abort(exc.code(), "Registry: " + exc.code().name)

    def Review(self, request, context):
        auth = [v for k, v in context.invocation_metadata() if k == "authorization"]
        if len(auth) != 1 or not hmac.compare_digest(auth[0].encode(), self.workflow_auth):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "workflow capability required")
        if not request.ref.id or request.ref.version < 1 or len(request.ref.sha256) != 32:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected exact module id, version and SHA-256")
        paths = REVIEW_POLICY.get(request.ref.id)
        if not paths and request.ref.id != PRICE_LEVEL_ROLE:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "no approved test suites for this module role")
        saved = self.registry_call(self.registry.GetForReview, registry_pb.GetForReviewRequest(ref=request.ref), context)
        if saved.ref != request.ref or hashlib.sha256(saved.yaml).digest() != request.ref.sha256:
            context.abort(grpc.StatusCode.DATA_LOSS, "module digest or reference mismatch")
        doc = read_module(saved.yaml)
        if (doc.id, doc.version) != (request.ref.id, request.ref.version):
            context.abort(grpc.StatusCode.DATA_LOSS, "module identity mismatch")
        definition = doc.definition.model_dump(mode="json", exclude_unset=True)
        reports, suites = [], []
        if doc.id == PRICE_LEVEL_ROLE:
            raw_suite = suite_for(definition)
            if raw_suite is None:
                evidence = {"role": doc.id, "contract": "equity_price_level@1", "reason": "invalid price contract"}
                receipt = self.registry_call(self.registry.RecordReview, registry_pb.RecordReviewRequest(
                    ref=request.ref, outcome=registry_pb.FAILED, evidence_json=json.dumps(evidence)), context)
                return pb.ReviewResult(review_id=receipt.review_id, outcome=registry_pb.FAILED,
                                       reason="invalid price contract")
            reports.append(run_suite_bytes(saved.yaml, raw_suite))
            suites.append(json.loads(raw_suite))
        else:
            for path in paths:
                remaining(context, 125)
                reports.append(run_suite(saved.yaml, path))
                suites.append(load_suite(path)[0])
        semantic = None
        failed = next((report for report in reports if not report["passed"]), None)
        if failed is None:
            try:
                semantic = assess(self.url, self.model, definition,
                                  [(suite, report["cases"])
                                   for suite, report in zip(suites, reports, strict=True)], remaining(context, 125))
            except HTTPError as exc:
                code = {429: grpc.StatusCode.RESOURCE_EXHAUSTED, 504: grpc.StatusCode.DEADLINE_EXCEEDED}
                context.abort(code.get(exc.code, grpc.StatusCode.UNAVAILABLE), f"LLM Gateway HTTP {exc.code}")
            except TimeoutError:
                context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "semantic review timed out")
            except (InvalidVerdict, URLError, OSError) as exc:
                context.abort(grpc.StatusCode.UNAVAILABLE, f"semantic review unavailable ({type(exc).__name__})")
            passed, reason = semantic["passed"], semantic["reason"]
        else:
            passed = False
            reason = f'{failed["suite"]}@{failed["version"]}: {failure_reason(failed["cases"])}'
        evidence = {"role": doc.id, "policy_sha256": POLICY_SHA256,
                    "tests": {"passed": failed is None, "suites": reports}, "semantic": semantic,
                    "model": self.model if semantic else None, "reason": reason}
        outcome = registry_pb.PASSED if passed else registry_pb.FAILED
        receipt = self.registry_call(self.registry.RecordReview, registry_pb.RecordReviewRequest(
            ref=request.ref, outcome=outcome, evidence_json=json.dumps(evidence, ensure_ascii=False)), context)
        return pb.ReviewResult(review_id=receipt.review_id, outcome=outcome, reason=reason)


def main():
    with grpc.insecure_channel(os.getenv("REGISTRY_TARGET", "module-registry:50051")) as channel:
        reviewer = Reviewer(registry_rpc.ModuleRegistryStub(channel), os.environ["REVIEW_WORKFLOW_TOKEN"],
                            os.environ["REGISTRY_REVIEWER_TOKEN"], os.getenv("LLM_BASE_URL", "http://llm-gateway:8080/v1"),
                            os.environ["REVIEW_MODEL"])
        server = grpc.server(ThreadPoolExecutor(max_workers=2), maximum_concurrent_rpcs=2,
                             options=(("grpc.max_receive_message_length", 32_768),))
        rpc.add_ReviewAgentServicer_to_server(reviewer, server)
        server.add_insecure_port("0.0.0.0:50051")
        server.start()
        server.wait_for_termination()


if __name__ == "__main__":
    main()
