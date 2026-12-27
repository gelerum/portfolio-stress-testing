"""Opt-in loopback integration with a real Registry/PostgreSQL and a stub HTTP model."""
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import uuid4

import grpc
import pytest
import server
import yaml
from review_agent import issuer_contract
from review_candidates import candidates
from simulation_engine.documents import read_module


def _current(name):
    return {"op": "current", "name": name}


def _literal(value, unit):
    return {"op": "literal", "value": value, "unit": unit}


def test_exact_version_admission():
    dsn = os.getenv("REVIEW_TEST_REGISTRY_DSN")
    if not dsn:
        pytest.skip("set REVIEW_TEST_REGISTRY_DSN to an isolated test database")
    from psycopg_pool import ConnectionPool
    from t_module_registry.server import create_server
    from t_module_registry.store import Store

    received = []
    unavailable = set()

    class Gateway(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            assert self.headers["X-LLM-Agent"] == "review-agent"
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            task = json.loads(payload["messages"][1]["content"])
            ids = [suite["id"] for suite in task["suites"]]
            received.extend(ids)
            if unavailable.intersection(ids):
                self.send_error(503)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {
                "content": json.dumps({"passed": True, "reason": "stub verdict"})}}]}).encode())

        def log_message(self, *_):
            pass

    tokens = {name: name[0] * 32 for name in ("builder", "reviewer", "developer", "coordinator")}
    tokens["workflow"] = "w" * 32

    def md(role):
        return (("authorization", "Bearer " + tokens[role]),)

    def channel(stack, service):
        port = service.add_insecure_port("127.0.0.1:0")
        service.start()
        stack.callback(lambda: service.stop(0).wait())
        return stack.enter_context(grpc.insecure_channel(f"127.0.0.1:{port}"))

    def rejects(code, call, request, role):
        with pytest.raises(grpc.RpcError) as error:
            call(request, metadata=md(role), timeout=10)
        assert error.value.code() == code

    pb = server.registry_pb
    library = Path(server.__file__).resolve().parents[1] / "module-registry/modules/base"
    with ExitStack() as stack:
        pool = stack.enter_context(ConnectionPool(dsn, min_size=1, max_size=2, open=False))
        store = Store(pool)
        store.initialize()
        registry = server.registry_rpc.ModuleRegistryStub(channel(stack, create_server(
            store, {name: value for name, value in tokens.items() if name != "workflow"})))
        gateway = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Gateway))
        thread = Thread(target=gateway.serve_forever, daemon=True)
        thread.start()
        stack.callback(gateway.shutdown)
        reviewer = server.Reviewer(registry, tokens["workflow"], tokens["reviewer"],
                                   f"http://127.0.0.1:{gateway.server_port}/v1", "stub")
        executor = stack.enter_context(ThreadPoolExecutor(max_workers=2))
        review_server = grpc.server(executor)
        server.rpc.add_ReviewAgentServicer_to_server(reviewer, review_server)
        review = server.rpc.ReviewAgentStub(channel(stack, review_server)).Review

        def register(role, original_version, *, bad=False, origin=None):
            raw = (library / f"{role}.v{original_version}.yaml").read_bytes()
            version = 100 + uuid4().int % 2_000_000_000
            raw = raw.replace(f"version: {original_version}\n".encode(), f"version: {version}\n".encode(), 1)
            if bad:
                raw = raw.replace(b"value: 0, unit:", b"value: 5, unit:", 1)
            return registry.Register(pb.RegisterRequest(yaml=raw, origin_run_id=origin or str(uuid4())),
                                     metadata=md("builder"), timeout=10).ref

        def register_definition(role, definition, origin):
            raw = json.dumps({"schema_version": "1", "id": role, "version": 100 + uuid4().int % 2_000_000_000,
                              "definition": definition}).encode()
            return registry.Register(pb.RegisterRequest(yaml=raw, origin_run_id=origin),
                                     metadata=md("builder"), timeout=10).ref

        def stored_result(review_id):
            with pool.connection() as conn:
                return conn.execute("SELECT passed, evidence FROM module_reviews WHERE review_id = %s",
                                    (review_id,)).fetchone()

        for role, version in (("oil_supply", 1), ("oil_price", 5)):
            origin = str(uuid4())
            ref = register(role, version, origin=origin)
            own_run = pb.ResolveRequest(ref=ref, run_id=origin)
            rejects(grpc.StatusCode.FAILED_PRECONDITION, registry.Resolve, own_run, "coordinator")
            result = review(server.pb.ReviewRequest(ref=ref), metadata=md("workflow"), timeout=10)
            assert result.outcome == pb.PASSED
            assert registry.Resolve(own_run, metadata=md("coordinator"), timeout=10).status == pb.AUTO_VERIFIED
            resolve = pb.ResolveRequest(ref=ref, run_id=str(uuid4()))
            rejects(grpc.StatusCode.FAILED_PRECONDITION, registry.Resolve, resolve, "coordinator")
            other_version = register(role, version)
            rejects(grpc.StatusCode.FAILED_PRECONDITION, registry.Approve,
                    pb.ApproveRequest(ref=other_version, review_id=result.review_id), "developer")
            approval = pb.ApproveRequest(ref=ref, review_id=result.review_id)
            assert registry.Approve(approval, metadata=md("developer"), timeout=10).status == pb.DEVELOPER_APPROVED
            assert registry.Resolve(resolve, metadata=md("coordinator"), timeout=10).ref == ref

        bad_ref = register("oil_supply", 1, bad=True)
        failed = review(server.pb.ReviewRequest(ref=bad_ref), metadata=md("workflow"), timeout=10)
        assert failed.outcome == pb.FAILED
        rejects(grpc.StatusCode.FAILED_PRECONDITION, registry.Approve,
                pb.ApproveRequest(ref=bad_ref, review_id=failed.review_id), "developer")
        assert received == ["hormuz_oil_supply", "tanker_grounding_oil_supply",
                            "hormuz_oil_price", "producer_expansion_oil_price"]

        equity = {f"asset_price_{ticker}": {"op": "multiply", "args": [
            _current(f"starting_asset_price_{ticker}"), _current(f"equity_price_ratio_{ticker}")]}
            for ticker in ("YDEX", "SBER")}
        interest = {issuer_contract.OUTPUT: {"op": "multiply", "args": [
            _current(issuer_contract.BALANCE), _current(issuer_contract.DELTA)]}}
        for role, outputs, events, expected_effects in (
                ("equity_price_level", equity, ["earnings-miss-equity", "takeover-bid-equity"],
                 [-50, -125, 30, 200]),
                (issuer_contract.ROLE, interest, ["lending-promo-cut", "lending-risk-repricing"], [-20000, 90000])):
            origin = str(uuid4())
            ref = register_definition(role, {"outputs": outputs}, origin)
            verdict = review(server.pb.ReviewRequest(ref=ref), metadata=md("workflow"), timeout=10)
            assert verdict.outcome == pb.PASSED
            passed, evidence = stored_result(verdict.review_id)
            assert passed and evidence["scenario_ids"] == events
            effects = [case for suite in evidence["tests"]["suites"] for case in suite["cases"]
                       if case.get("comparison") == "stress_minus_baseline"]
            assert [case["actual"]["series"]["2025-03-02"] for case in effects] == expected_effects
            assert all(case["passed"] and case["metrics"] == {
                "max_normalized_error_pct": 0, "mape_pct": None, "nrmse_pct": 0} for case in effects)
            admission = registry.Resolve(pb.ResolveRequest(ref=ref, run_id=origin), metadata=md("coordinator"))
            assert admission.status == pb.AUTO_VERIFIED

        # Bias only the closure-day portfolio mark: <1% of the level, >1% of the shock effect.
        portfolio = yaml.safe_load((library / "portfolio.v5.yaml").read_bytes())["definition"]
        mark = portfolio["outputs"]["portfolio_rub"]
        deduction = {"op": "if", "args": [
            {"op": "eq", "args": [_current("asset_price_SBER"), _literal(100, "RUB/share")]},
            _literal(6, "RUB"), _literal(0, "RUB")]}
        portfolio["outputs"]["portfolio_rub"] = {"op": "subtract", "args": [mark, deduction]}
        origin = str(uuid4())
        ref = register_definition("portfolio", portfolio, origin)
        called = received.copy()
        verdict = review(server.pb.ReviewRequest(ref=ref), metadata=md("workflow"), timeout=10)
        assert verdict.outcome == pb.FAILED and "stress_minus_baseline" in verdict.reason
        assert received == called
        passed, evidence = stored_result(verdict.review_id)
        assert not passed
        failures = [case for suite in evidence["tests"]["suites"] for case in suite["cases"] if not case["passed"]]
        assert [case["name"] for case in failures] == ["portfolio_rub_stress_minus_baseline"]
        assert failures[0]["metrics"]["max_normalized_error_pct"] == pytest.approx(600 / 460)
        rejects(grpc.StatusCode.FAILED_PRECONDITION, registry.Resolve,
                pb.ResolveRequest(ref=ref, run_id=origin), "coordinator")
        rejects(grpc.StatusCode.FAILED_PRECONDITION, registry.Approve,
                pb.ApproveRequest(ref=ref, review_id=verdict.review_id), "developer")

        for role, raw in sorted(candidates().items()):
            origin = str(uuid4())
            ref = registry.Register(pb.RegisterRequest(yaml=raw, origin_run_id=origin),
                                    metadata=md("builder"), timeout=10).ref
            assert (ref.id, ref.version, ref.sha256) == (role, read_module(raw).version, hashlib.sha256(raw).digest())
            verdict = review(server.pb.ReviewRequest(ref=ref), metadata=md("workflow"), timeout=15)
            assert verdict.outcome == pb.PASSED, (role, verdict.reason)
            passed, evidence = stored_result(verdict.review_id)
            assert passed and len(evidence["scenario_ids"]) >= 2, role
            admit = registry.Resolve(pb.ResolveRequest(ref=ref, run_id=origin), metadata=md("coordinator"))
            assert admit.status == pb.AUTO_VERIFIED, role

        unavailable.add("hormuz_oil_supply")
        draft = register("oil_supply", 1)
        rejects(grpc.StatusCode.UNAVAILABLE, review, server.pb.ReviewRequest(ref=draft), "workflow")
        assert registry.GetForReview(pb.GetForReviewRequest(ref=draft), metadata=md("reviewer"),
                                     timeout=10).status == pb.UNVERIFIED
