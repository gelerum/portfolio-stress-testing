import hashlib
import hmac
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError

import grpc
from review_policy import CATALOG_SHA256, POLICY_SHA256, review_plan
from scenario_runner import InvalidModuleContract, run_review
from semantic_review import InvalidVerdict, assess
from simulation_engine.documents import read_module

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
    if day := case.get("failed_date"):
        want = expected["series"].get(day)
        got = actual["series"].get(day)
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
        try:
            plan = review_plan(request.ref.id)
        except ValueError as exc:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, str(exc))
        saved = self.registry_call(self.registry.GetForReview, registry_pb.GetForReviewRequest(ref=request.ref), context)
        if saved.ref != request.ref or hashlib.sha256(saved.yaml).digest() != request.ref.sha256:
            context.abort(grpc.StatusCode.DATA_LOSS, "module digest or reference mismatch")
        doc = read_module(saved.yaml)
        if (doc.id, doc.version) != (request.ref.id, request.ref.version):
            context.abort(grpc.StatusCode.DATA_LOSS, "module identity mismatch")
        definition = doc.definition.model_dump(mode="json", exclude_unset=True)
        try:
            tests, suites = run_review(saved.yaml, definition, plan, before_suite=lambda: remaining(context, 125))
        except InvalidModuleContract as exc:
            evidence = {"role": plan[0], "catalog_sha256": CATALOG_SHA256, "reason": str(exc)}
            receipt = self.registry_call(self.registry.RecordReview, registry_pb.RecordReviewRequest(
                ref=request.ref, outcome=registry_pb.FAILED, evidence_json=json.dumps(evidence)), context)
            return pb.ReviewResult(review_id=receipt.review_id, outcome=registry_pb.FAILED, reason=str(exc),
                repair_hint="Модуль не соответствует контракту роли: проверь поля, единицы и допустимые операции.")
        semantic = None
        failed = next((report for report in tests["suites"] if not report["passed"]), None)
        if failed is None:
            cases = [(suite, report["cases"])
                     for suite, report in zip(suites, tests["suites"], strict=True)]
            # The Codex Gateway serves one request at a time. A transient 429 is
            # not a negative review; retry briefly within the RPC deadline.
            for attempt in range(3):
                try:
                    semantic = assess(self.url, self.model, definition, cases, remaining(context, 125))
                    break
                except HTTPError as exc:
                    if exc.code == 429 and attempt < 2 and remaining(context, 125) > 2 ** attempt + 5:
                        time.sleep(2 ** attempt)
                        continue
                    code = {429: grpc.StatusCode.RESOURCE_EXHAUSTED, 504: grpc.StatusCode.DEADLINE_EXCEEDED}
                    context.abort(code.get(exc.code, grpc.StatusCode.UNAVAILABLE), f"LLM Gateway HTTP {exc.code}")
                except TimeoutError:
                    context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "semantic review timed out")
                except (InvalidVerdict, URLError, OSError) as exc:
                    context.abort(grpc.StatusCode.UNAVAILABLE, f"semantic review unavailable ({type(exc).__name__})")
            passed, reason = semantic["passed"], semantic["reason"]
            repair_hint = "" if passed else " ".join(reason.split())[:1000]
        else:
            passed = False
            repair_hint = ("Расчёт не прошёл обязательный сценарный тест. Проверь формулу, единицы, знак "
                           "и граничные условия по исходному контракту; не подгоняй ответ под тест.")
            scenario = f'{failed["scenario_id"]}: ' if "scenario_id" in failed else ""
            reason = f'{scenario}{failed["suite"]}@{failed["version"]}: {failure_reason(failed["cases"])}'
        evidence = {"role": tests["role"], "policy_sha256": POLICY_SHA256,
                    "catalog_sha256": CATALOG_SHA256, "scenario_ids": tests["scenario_ids"],
                    "scoring_policy_sha256": tests["scoring_policy_sha256"], "scoring_policy": tests["scoring_policy"],
                    "tests": {"passed": tests["passed"], "suites": tests["suites"]}, "semantic": semantic,
                    "model": self.model if semantic else None, "reason": reason}
        outcome = registry_pb.PASSED if passed else registry_pb.FAILED
        receipt = self.registry_call(self.registry.RecordReview, registry_pb.RecordReviewRequest(
            ref=request.ref, outcome=outcome, evidence_json=json.dumps(evidence, ensure_ascii=False)), context)
        return pb.ReviewResult(review_id=receipt.review_id, outcome=outcome, reason=reason, repair_hint=repair_hint)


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
