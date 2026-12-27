import copy
import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from uuid import uuid4

import grpc
from scenario_workflow import (
    ScenarioAgent,
    create_server,
    market_pb,
    pb,
    registry_pb,
    report_pb,
    report_rpc,
    rpc,
)


class ScenarioAgentTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.portfolio = root / "portfolio.json"
        self.portfolio.write_text(json.dumps({
            "portfolio_snapshot_id": "p1", "as_of": "2026-02-25T18:00:00+03:00",
            "valuation_currency": "RUB", "total_positions_value": "100",
            "positions": [{"instrument_uid": "uid", "ticker": "T", "instrument_type": "share",
                           "quantity_unit": "security", "quantity": "2", "position_value_in_valuation_currency": "100"}],
        }))
        self.digest = hashlib.sha256(self.portfolio.read_bytes()).digest()
        self.manifest = root / "scenarios.json"
        self.entry = {
            "scenario_id": "vetted", "portfolio_snapshot_id": "p1", "portfolio_sha256": self.digest.hex(),
            "title": "vetted", "description": "Pinned scenario", "kind": "portfolio", "source": "article:p1",
            "source_ids": ["article:p1"], "history_start": "2022-01-01",
            "base": {"timeline": {"start": "2026-02-26", "end": "2026-02-27"},
                     "fields": {"shock": {"kind": "bool", "unit": "1"}},
                     "drivers": {"quantity_T": {"default": 2}, "shock": {"default": False}}},
            "stress_drivers": {"shock": {"default": True}}, "bindings": {},
            "modules": [{"id": "portfolio", "version": 3, "sha256": "ab" * 32}],
        }
        self.save()
        self.comparison = Mock()
        self.comparison.RunComparison.return_value = pb.ScenarioReport(scenario_id="vetted")
        self.market = Mock()
        self.builder = Mock()
        self.review = Mock()
        server = create_server(ScenarioAgent(self.comparison, self.portfolio, self.manifest, "x" * 32, "y" * 32,
                                             market=self.market, probe_token="z" * 32, plan_token="P" * 32,
                                             builder=self.builder, builder_token="B" * 32,
                                             review=self.review, review_token="R" * 32))
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        self.addCleanup(lambda: server.stop(0).wait())
        channel = self.enterContext(grpc.insecure_channel(f"127.0.0.1:{port}"))
        self.stub = rpc.ScenarioAgentStub(channel)
        self.planner = report_rpc.ScenarioPlannerStub(channel)
        self.meta = {"metadata": (("authorization", "Bearer " + "x" * 32),), "timeout": 5}

    def save(self):
        self.manifest.write_text(json.dumps({"schema_version": 1, "scenarios": [self.entry]}))

    def request(self, scenario_id="vetted"):
        return pb.RunScenarioRequest(scenario_id=scenario_id, portfolio_snapshot_id="p1",
                                     portfolio_sha256=self.digest)

    def test_only_vetted_holdings_and_scenario_are_forwarded(self):
        found = self.stub.ListSupported(pb.SupportedRequest(portfolio_snapshot_id="p1", portfolio_sha256=self.digest),
                                        **self.meta)
        self.assertEqual([(i.scenario_id, i.end_date, i.available) for i in found.scenarios],
                         [("vetted", "2026-02-27", True)])
        self.assertEqual(self.stub.RunScenario(self.request(), **self.meta).scenario_id, "vetted")
        call = self.comparison.RunComparison.call_args
        spec = call.args[0]
        self.assertFalse(spec.base.snapshot_json)
        self.assertEqual(spec.market_inputs.history_start, "2022-01-01")
        self.assertEqual(list(spec.context.source_ids), ["article:p1"])
        self.market.CheckArchive.assert_not_called()
        self.assertEqual(json.loads(spec.base.scenario_yaml)["drivers"]["shock"], {"default": False})
        self.assertEqual(json.loads(spec.stress_scenario_yaml)["drivers"]["shock"], {"default": True})
        self.assertEqual(spec.base.modules[0].version, 3)
        self.assertEqual(list(spec.tickers), ["T"])
        self.assertEqual(call.kwargs["metadata"], (("authorization", "Bearer " + "y" * 32),))

    def test_selectable_end_date_shortens_both_branches_and_driver_periods(self):
        start, selected, end = '2026-02-26', '2026-02-27', '2026-03-02'
        self.entry['base']['timeline'].update(end=end, sessions=[start, selected, end])
        self.entry['base']['drivers']['shock']['periods'] = [{'start': end, 'end': end, 'value': False}]
        self.entry['stress_drivers']['shock']['periods'] = [{'start': start, 'end': end, 'value': True}]
        self.save()
        found = self.stub.ListSupported(pb.SupportedRequest(portfolio_snapshot_id='p1', portfolio_sha256=self.digest),
                                        **self.meta)
        self.assertEqual(list(found.scenarios[0].selectable_end_dates), [start, selected, end])
        request = self.request()
        plan_access = {'metadata': (('authorization', 'Bearer ' + 'P' * 32),), 'timeout': 5}
        job = report_pb.BuildScenarioRequest(run_id=str(uuid4()), selection=request, ready_only=True)
        job.selection.end_date = selected
        comparison = self.planner.BuildScenario(job, **plan_access).comparison
        base, stress = [json.loads(payload) for payload in (comparison.base.scenario_yaml, comparison.stress_scenario_yaml)]
        self.assertEqual(base['timeline'], {'start': start, 'end': selected, 'sessions': [start, selected]})
        self.assertEqual(stress['timeline'], base['timeline'])
        self.assertEqual(base['drivers']['shock']['periods'], [])
        self.assertEqual(stress['drivers']['shock']['periods'], [{'start': start, 'end': selected, 'value': True}])
        self.assertEqual(comparison.market_inputs.history_start, '2022-01-01')
        self.assertIn(f'Дата окончания выбрана пользователем: {selected}.', comparison.context.assumptions)
        job.selection.end_date = ''
        comparison = self.planner.BuildScenario(job, **plan_access).comparison
        self.assertEqual(json.loads(comparison.base.scenario_yaml)['timeline']['end'], end)
        for invalid in ['2026-02-25', '2026-02-28', '2026-03-03']:
            with self.subTest(end_date=invalid), self.assertRaises(grpc.RpcError) as error:
                request.end_date = invalid
                self.stub.RunScenario(request, **self.meta)
            self.assertEqual(error.exception.code(), grpc.StatusCode.INVALID_ARGUMENT)
            self.assertEqual(error.exception.details(), 'scenario_horizon_unavailable')
        self.comparison.RunComparison.assert_not_called()

    def test_single_session_keeps_its_fixed_horizon(self):
        self.entry['base']['timeline']['end'] = '2026-02-26'
        self.save()
        found = self.stub.ListSupported(pb.SupportedRequest(portfolio_snapshot_id='p1', portfolio_sha256=self.digest),
                                        **self.meta)
        self.assertFalse(found.scenarios[0].selectable_end_dates)
        request = self.request()
        request.end_date = '2026-02-26'
        with self.assertRaises(grpc.RpcError) as error:
            self.stub.RunScenario(request, **self.meta)
        self.assertEqual(error.exception.details(), 'scenario_horizon_unavailable')
        self.comparison.RunComparison.assert_not_called()

    def test_selected_recommendation_requires_exact_plan_and_preserves_provenance(self):
        payload = json.dumps({"id": "news-1", "title": "Selected title", "description": "Exact hypothesis",
                              "source_ids": ["news:1"], "assumptions": ["If A"], "kind": "portfolio",
                              "event_context": "Event A", "outcomes": [{"title": "B", "portfolio_channel": "C"}]}).encode()
        ident = "rec-" + hashlib.sha256(self.digest + payload).hexdigest()
        selection = self.request(ident)
        selection.recommendation_json = payload
        job = report_pb.BuildScenarioRequest(run_id=str(uuid4()), selection=selection)
        meta = {"metadata": (("authorization", "Bearer " + "P" * 32),), "timeout": 3}
        with self.assertRaises(grpc.RpcError) as error:
            self.planner.BuildScenario(job, **meta)
        self.assertEqual(error.exception.code(), grpc.StatusCode.FAILED_PRECONDITION)
        self.assertEqual(error.exception.details(), "recommendation_plan_unavailable")
        self.builder.Build.assert_not_called()
        self.review.Review.assert_not_called()
        self.entry.update(scenario_id=ident, assumptions=["If A", "Fixed shock, not a forecast"])
        self.save()
        ctx = self.planner.BuildScenario(job, **meta).comparison.context
        self.assertEqual((ctx.title, ctx.selection_reason, ctx.source),
                         ("Selected title", "Exact hypothesis", "Scenario Discovery"))
        self.assertEqual(list(ctx.source_ids), ["news:1"])
        self.assertEqual(ctx.selected_recommendation_json, payload)
        self.assertEqual(list(ctx.assumptions), ["If A", "Допущение расчётного плана: Fixed shock, not a forecast"])
        for changed in (b"", payload + b" "):
            job.selection.recommendation_json = changed
            with self.assertRaises(grpc.RpcError) as error:
                self.planner.BuildScenario(job, **meta)
            self.assertEqual(error.exception.code(), grpc.StatusCode.INVALID_ARGUMENT)
        self.comparison.RunComparison.assert_not_called()

    def test_runtime_direct_recommendation_selects_pinned_ref_and_builds_missing_role(self):
        entry = self.entry
        entry["direct_equity_recommendation"] = True
        base = entry["base"]
        base["timeline"]["end"] = base["timeline"]["start"]
        base["fields"].update(equity_price_ratio_T={"kind": "number", "unit": "1"},
                              starting_asset_price_T={"kind": "number", "unit": "RUB/share"},
                              asset_price_T={"kind": "number", "unit": "RUB/share"})
        base["drivers"].update(equity_price_ratio_T={"default": 1}, starting_asset_price_T={"default": 50})
        base["initial"] = {"asset_price_T": [50]}
        entry["market_baselines"] = {"T": {"dataset": "moex.close.T", "unit": "RUB/share", "drivers":
                                           ["starting_asset_price_T"], "initial": ["asset_price_T"], "max_age_days": 7}}
        entry["stress_drivers"] = {"equity_price_ratio_T": {"default": .9}}
        entry["missing_modules"] = {"equity_shock_leader": {"requirements": "Fixed direct price formula",
                                                             "outputs": ["asset_price_T"]}}
        self.save()
        self.builder.Build.side_effect = lambda request, **_: registry_pb.ModuleRef(
            id=request.module_id, version=request.version, sha256=b"b" * 32)
        review_pb = grpc.protos("review_agent/v1/review.proto")
        self.review.Review.return_value = review_pb.ReviewResult(outcome=registry_pb.PASSED, review_id="verified")
        self.market.CheckArchive.return_value.available = True
        self.stub.ListSupported(pb.SupportedRequest(portfolio_snapshot_id="p1", portfolio_sha256=self.digest), **self.meta)
        self.builder.Build.assert_not_called()
        meta = {"metadata": (("authorization", "Bearer " + "P" * 32),), "timeout": 3}
        hypothesis = {"kind": "portfolio", "title": "Прямой стресс цены акций: T", "assumptions": [],
                      "description": "Прямой стресс цены акций на 2026-02-26: T −7.25%.", "source_ids": ["news:1"]}

        def build(card):
            payload = json.dumps(card, ensure_ascii=False).encode()
            selection = self.request("rec-" + hashlib.sha256(self.digest + payload).hexdigest())
            selection.recommendation_json = payload
            run_id = str(uuid4())
            plan = self.planner.BuildScenario(report_pb.BuildScenarioRequest(run_id=run_id, selection=selection), **meta)
            self.assertEqual(plan.comparison.context.selected_recommendation_json, payload)
            return plan, run_id

        baseline = entry["market_baselines"].pop("T")
        for baselines in ({}, {"T": baseline | {"dataset": "moex.close.SBER"}},
                          {"T": baseline | {"drivers": []}}, {"T": baseline | {"initial": []}}):
            entry["market_baselines"] = baselines
            self.save()
            with self.assertRaises(grpc.RpcError) as error:
                build(hypothesis)
            self.assertEqual(error.exception.details(), "recommendation_plan_unavailable")
        self.builder.Build.assert_not_called()
        self.review.Review.assert_not_called()
        entry["market_baselines"] = {"T": baseline}
        self.save()
        plan, run_id = build(hypothesis)
        comparison = plan.comparison
        self.assertEqual(comparison.market_inputs.baselines["T"].binding.dataset, "moex.close.T")
        self.assertEqual([(ref.id, ref.version) for ref in comparison.base.modules][:1], [("portfolio", 3)])
        self.assertEqual(comparison.base.modules[0].sha256, b"\xab" * 32)
        self.assertEqual(comparison.base.modules[1], plan.generated[0].ref)
        self.assertEqual(plan.generated[0].review_id, "verified")
        self.assertEqual(json.loads(comparison.base.scenario_yaml)["drivers"]["equity_price_ratio_T"], {"default": 1})
        self.assertEqual(json.loads(comparison.stress_scenario_yaml)["drivers"]["equity_price_ratio_T"], {"default": .9275})
        request = self.builder.Build.call_args.args[0]
        self.assertEqual(request.origin_run_id, run_id)
        self.assertEqual(list(request.outputs), ["asset_price_T"])
        self.assertIn("equity_price_ratio_T", request.scope.fields)
        self.assertEqual(self.review.Review.call_args.args[0].ref, plan.generated[0].ref)
        self.comparison.RunComparison.assert_not_called()

        # When a recipe pins a reusable exact module, do not call either agent again.
        entry.pop("missing_modules")
        ref = plan.generated[0].ref
        entry["modules"].append({"id": ref.id, "version": ref.version, "sha256": ref.sha256.hex()})
        self.save()
        reused, _ = build(hypothesis)
        self.assertEqual(reused.comparison.base.modules[1], ref)
        self.assertFalse(reused.generated)  # Runtime still requires DEVELOPER_APPROVED for this pinned ref.

        for card in (hypothesis | {"description": "Сбер снизит ставки на 7.25%."},
                     hypothesis | {"description": hypothesis["description"].replace("02-26", "02-27")},
                     hypothesis | {"outcomes": [{"title": "Дополнительное условие"}]}):
            with self.assertRaises(grpc.RpcError) as error:
                build(card)
            self.assertEqual(error.exception.details(), "recommendation_plan_unavailable")
        self.builder.Build.assert_called_once()
        self.review.Review.assert_called_once()

    def test_historical_close_plan_uses_verified_ratio_not_rounded_card_value(self):
        from datetime import UTC, datetime
        from decimal import Decimal

        market = Mock()
        agent = ScenarioAgent(Mock(), self.portfolio, self.manifest, "x" * 32, "y" * 32,
                              market=market, probe_token="z" * 32)
        context = Mock()
        context.time_remaining.return_value = None
        portfolio = ("p1", self.digest.hex(), datetime(2026, 11, 28, tzinfo=UTC), {"SBER": Decimal(2)})
        card = {"kind": "portfolio", "title": "Повтор движения SBER 2026-11-27", "assumptions": [],
                "description": "Повтор закрытий MOEX для SBER на 2026-11-27: +1.22% к предыдущему закрытию. "
                               "Однократная переоценка; остальные цены неизменны. Не прогноз."}
        entry = self.entry | {"direct_equity_recommendation": True,
            "base": {"timeline": {"start": "2026-11-30", "end": "2026-11-30"},
                     "drivers": {"equity_price_ratio_SBER": {"default": 1}}},
            "stress_drivers": {"equity_price_ratio_SBER": {"default": .9}},
            "market_baselines": {"SBER": {"dataset": "moex.close.SBER", "unit": "RUB/share",
                "drivers": ["starting_asset_price_SBER"], "initial": ["asset_price_SBER"]}}}
        entries = {"recipe": entry}
        market.EquityCloseMove.return_value = market_pb.EquityCloseMoveResult(
            previous_day="2026-11-26", previous_close=285.11, close=288.6)
        plan = agent._historical_close_plan(card, entries, portfolio, context)
        expected = float(Decimal("288.6") / Decimal("285.11"))
        self.assertEqual(plan["stress_drivers"]["equity_price_ratio_SBER"], {"default": expected})
        req = market.EquityCloseMove.call_args.args[0]
        self.assertEqual((req.day, req.as_of), ("2026-11-27", "2026-11-28"))
        market.EquityCloseMove.return_value.close = 280
        self.assertIsNone(agent._historical_close_plan(card, entries, portfolio, context))

    def test_educational_bond_is_excluded_but_bound_to_exact_snapshot(self):
        doc = json.loads(self.portfolio.read_bytes())
        doc.update(synthetic_holdings=True, total_positions_value="150")
        doc["positions"].append(dict(doc["positions"][0], instrument_uid="demo-RU000A107RZ0",
                                     ticker="RU000A107RZ0", instrument_type="bond",
                                     quantity="1", position_value_in_valuation_currency="50"))
        self.portfolio.write_text(json.dumps(doc))
        self.digest = hashlib.sha256(self.portfolio.read_bytes()).digest()
        self.entry["portfolio_sha256"] = self.digest.hex()
        self.save()
        self.stub.RunScenario(self.request(), **self.meta)
        plan = self.comparison.RunComparison.call_args.args[0]
        self.assertEqual(list(plan.tickers), ["T"])
        self.assertEqual(plan.unmodeled_positions, 1)
        self.assertEqual(plan.context.portfolio_sha256, self.digest)
        self.assertIn("RU000A107RZ0", plan.context.assumptions[-1])
        supported = self.stub.ListSupported(pb.SupportedRequest(portfolio_snapshot_id="p1", portfolio_sha256=self.digest,
                                                               prepared_only=True), **self.meta)
        card, = supported.scenarios
        self.assertTrue(card.prepared)
        self.assertTrue(card.limited_portfolio_coverage)

    def test_planner_builds_and_reviews_only_in_the_current_run(self):
        run_id = str(uuid4())
        job = report_pb.BuildScenarioRequest(run_id=run_id, selection=self.request())
        with self.assertRaises(grpc.RpcError) as error:
            self.planner.BuildScenario(job, **self.meta)
        self.assertEqual(error.exception.code(), grpc.StatusCode.PERMISSION_DENIED)
        plan_access = (("authorization", "Bearer " + "P" * 32),)
        plan = self.planner.BuildScenario(job, metadata=plan_access, timeout=3)
        self.assertEqual((plan.comparison.context.run_id, plan.comparison.base.run_id), (run_id, run_id))
        self.assertFalse(plan.generated)
        self.comparison.RunComparison.assert_not_called()
        self.builder.Build.assert_not_called()
        self.review.Review.assert_not_called()

        self.entry["missing_modules"] = {"transit": {"requirements": "pinned contract", "outputs": ["flow"]}}
        self.entry["base"]["fields"]["flow"] = {"kind": "number", "unit": "1"}
        self.entry["base"]["observed"] = {"source_flow": {"kind": "number", "unit": "1"}}
        self.entry["bindings"] = {"source_flow": {"dataset": "fixture.flow", "unit": "1"}}
        self.market.CheckArchive.return_value.available = True
        self.save()
        supported = self.stub.ListSupported(pb.SupportedRequest(portfolio_snapshot_id="p1", portfolio_sha256=self.digest),
                                            **self.meta)
        self.assertTrue(supported.scenarios[0].available)
        self.assertFalse(supported.scenarios[0].prepared)
        prepared_cards = self.stub.ListSupported(pb.SupportedRequest(portfolio_snapshot_id="p1",
            portfolio_sha256=self.digest, prepared_only=True), **self.meta)
        self.assertFalse(prepared_cards.scenarios)
        self.builder.Build.assert_not_called()
        self.builder.Build.side_effect = lambda request, **_: registry_pb.ModuleRef(
            id=request.module_id, version=request.version, sha256=b"x" * 32)
        review_pb = grpc.protos("review_agent/v1/review.proto")
        self.review.Review.return_value = review_pb.ReviewResult(outcome=registry_pb.PASSED, review_id="recorded")
        prepared = self.planner.BuildScenario(job, metadata=plan_access, timeout=3)
        self.assertEqual(prepared.comparison.base.modules[-1], prepared.generated[0].ref)
        self.assertEqual(prepared.generated[0].review_id, "recorded")
        build_call = self.builder.Build.call_args
        self.assertEqual((build_call.args[0].origin_run_id, build_call.args[0].requirements), (run_id, "pinned contract"))
        self.assertEqual(list(build_call.args[0].scope.fields), ["flow", "shock"])
        binding = build_call.args[0].scope.observed["source_flow"]
        self.assertEqual((binding.dataset, binding.kind, binding.unit), ("fixture.flow", "number", "1"))
        self.assertEqual(build_call.kwargs["metadata"], (("authorization", "Bearer " + "B" * 32),))
        review_call = self.review.Review.call_args
        self.assertEqual(review_call.args[0], review_pb.ReviewRequest(ref=prepared.generated[0].ref))
        self.assertEqual(review_call.kwargs["metadata"], (("authorization", "Bearer " + "R" * 32),))
        self.review.Review.return_value.outcome = registry_pb.FAILED
        with self.assertRaises(grpc.RpcError) as error:
            self.planner.BuildScenario(job, metadata=plan_access, timeout=3)
        self.assertEqual(error.exception.code(), grpc.StatusCode.FAILED_PRECONDITION)
        self.comparison.RunComparison.assert_not_called()

    def test_planner_rebuilds_after_recorded_review_failure_only_once(self):
        self.entry["missing_modules"] = {"transit": {"requirements": "pinned contract", "outputs": ["flow"]}}
        self.entry["base"]["fields"]["flow"] = {"kind": "number", "unit": "1"}
        self.save()
        build_pb = grpc.protos("module_builder/v1/builder.proto")
        review_pb = grpc.protos("review_agent/v1/review.proto")
        self.builder.Build.side_effect = lambda request, **_: registry_pb.ModuleRef(
            id=request.module_id, version=request.version, sha256=hashlib.sha256(str(request.version).encode()).digest())
        failed = review_pb.ReviewResult(outcome=registry_pb.FAILED, review_id="rejected", reason="audit-only details",
                                        repair_hint="Проверь знак по контракту.")
        passed = review_pb.ReviewResult(outcome=registry_pb.PASSED, review_id="accepted")
        plan_access = (("authorization", "Bearer " + "P" * 32),)
        for fixed in (True, False):
            with self.subTest(fixed=fixed):
                self.builder.Build.reset_mock()
                self.review.Review.reset_mock(side_effect=True)
                self.review.Review.side_effect = [failed, passed if fixed else failed]
                job = report_pb.BuildScenarioRequest(run_id=str(uuid4()), selection=self.request())
                if fixed:
                    plan = self.planner.BuildScenario(job, metadata=plan_access, timeout=3)
                else:
                    with self.assertRaises(grpc.RpcError) as error:
                        self.planner.BuildScenario(job, metadata=plan_access, timeout=3)
                    self.assertEqual(error.exception.code(), grpc.StatusCode.FAILED_PRECONDITION)
                    self.assertEqual(error.exception.details(), "module_review_failed")
                first, second = [call.args[0] for call in self.builder.Build.call_args_list]
                rejected, reviewed = [call.args[0].ref for call in self.review.Review.call_args_list]
                self.assertEqual(first.origin_run_id, job.run_id)
                self.assertFalse(first.HasField("review_feedback"))
                self.assertNotEqual(first.version, second.version)
                self.assertEqual((rejected.version, reviewed.version), (first.version, second.version))
                self.assertEqual(second.review_feedback, build_pb.ReviewFeedback(
                    rejected_ref=rejected, review_id=failed.review_id, hint=failed.repair_hint))
                same_contract = build_pb.BuildRequest()
                same_contract.CopyFrom(second)
                same_contract.ClearField("review_feedback")
                same_contract.version = first.version
                self.assertEqual(first, same_contract)
                if fixed:
                    self.assertEqual(list(plan.generated), [report_pb.ModuleQualification(ref=reviewed, review_id="accepted")])
                    self.assertIn(reviewed, plan.comparison.base.modules)
                    self.assertNotIn(rejected, plan.comparison.base.modules)
                self.comparison.RunComparison.assert_not_called()

    def test_planner_qualifies_each_required_module_for_one_run(self):
        self.entry["missing_modules"] = {
            "transit": {"requirements": "produce transit", "outputs": ["flow"]},
            "supply": {"requirements": "produce supply", "outputs": ["supply_flow"]},
        }
        self.entry["base"]["fields"].update({name: {"kind": "number", "unit": "1"}
                                             for name in ("flow", "supply_flow")})
        self.save()
        run_id = str(uuid4())
        self.builder.Build.side_effect = lambda request, **_: registry_pb.ModuleRef(
            id=request.module_id, version=request.version, sha256=b"x" * 32)
        review_pb = grpc.protos("review_agent/v1/review.proto")
        self.review.Review.side_effect = [review_pb.ReviewResult(outcome=registry_pb.PASSED, review_id=key)
                                         for key in ("supply-review", "transit-review")]
        job = report_pb.BuildScenarioRequest(run_id=run_id, selection=self.request())
        plan = self.planner.BuildScenario(job, metadata=(("authorization", "Bearer " + "P" * 32),), timeout=3)
        self.assertEqual([(item.ref.id, item.review_id) for item in plan.generated],
                         [("supply", "supply-review"), ("transit", "transit-review")])
        self.assertEqual(list(plan.comparison.base.modules)[-2:], [item.ref for item in plan.generated])
        self.assertEqual([call.args[0].origin_run_id for call in self.builder.Build.call_args_list], [run_id, run_id])
        self.assertEqual([call.args[0].ref for call in self.review.Review.call_args_list],
                         [item.ref for item in plan.generated])
        self.review.Review.side_effect = [review_pb.ReviewResult(outcome=registry_pb.PASSED, review_id="first"),
                                         review_pb.ReviewResult(outcome=registry_pb.FAILED, review_id="second")]
        job.run_id = str(uuid4())
        with self.assertRaises(grpc.RpcError) as error:
            self.planner.BuildScenario(job, metadata=(("authorization", "Bearer " + "P" * 32),), timeout=3)
        self.assertEqual(error.exception.code(), grpc.StatusCode.FAILED_PRECONDITION)
        self.assertEqual(error.exception.details(), "module_review_failed")
        self.comparison.RunComparison.assert_not_called()

    def test_custom_plan_requires_explicit_shock_and_does_not_substitute_card(self):
        self.entry["base"]["drivers"]["supply_ratio"] = {"default": 1}
        self.entry["base"]["fields"] = {"supply_ratio": {"kind": "number", "unit": "1"}}
        self.entry["stress_drivers"] = {"supply_ratio": {"default": .95}}
        run_id = str(uuid4())
        selection = self.request("")
        selection.custom_description = "Предложение нефти: −7,25%"
        job = report_pb.BuildScenarioRequest(run_id=run_id, selection=selection)
        plan_access = {"metadata": (("authorization", "Bearer " + "P" * 32),), "timeout": 3}
        with self.assertRaises(grpc.RpcError) as err:
            self.planner.BuildScenario(job, **plan_access)
        self.assertEqual(err.exception.details(), "custom_template_unavailable")
        self.entry["custom_oil_supply"] = True
        self.save()
        found = self.stub.ListSupported(pb.SupportedRequest(portfolio_snapshot_id="p1", portfolio_sha256=self.digest),
                                        **self.meta)
        self.assertTrue(found.custom_oil_supply_supported)
        for description, code in (("Эскалация США и Ирана", "custom_model_unavailable"),
                                  ("ЦБ повысит ставку на 2 п.п.", "custom_model_unavailable"),
                                  ("Предложение нефти: не задано", "custom_needs_parameters"),
                                  ("Предложение нефти: −21%", "custom_shock_out_of_range"),
                                  ("Предложение нефти: −0%", "custom_shock_out_of_range")):
            job.selection.custom_description = description
            with self.assertRaises(grpc.RpcError) as err:
                self.planner.BuildScenario(job, **plan_access)
            self.assertEqual(err.exception.code(), grpc.StatusCode.INVALID_ARGUMENT)
            self.assertEqual(err.exception.details(), code)
        job.selection.custom_description = "Гипотеза: сокращение экспорта\nПредложение нефти: −7,25%"
        plan = self.planner.BuildScenario(job, **plan_access).comparison
        self.assertEqual(plan.context.scenario_id, f"custom-{run_id}")
        self.assertFalse(plan.context.source_ids)
        self.assertFalse(plan.HasField("rebalance"))
        self.assertEqual(json.loads(plan.base.scenario_yaml)["drivers"]["supply_ratio"], {"default": 1})
        self.assertEqual(json.loads(plan.stress_scenario_yaml)["drivers"]["supply_ratio"], {"default": .9275})
        self.assertEqual(plan.base.modules[0].sha256, bytes.fromhex("ab" * 32))
        self.builder.Build.assert_not_called()
        self.review.Review.assert_not_called()
        self.comparison.RunComparison.assert_not_called()

    def test_variant_groups_reject_different_base_and_duplicate_overrides(self):
        entry = self.entry
        entry["variant_group"] = {"id": "example", "title": "Shared title", "description": "Shared inputs", "label": "I"}
        alt = copy.deepcopy(entry)
        alt["scenario_id"] = "alternative"
        alt["variant_group"]["label"] = "II"
        lookup = pb.SupportedRequest(portfolio_snapshot_id="p1", portfolio_sha256=self.digest)

        def write_pair():
            self.manifest.write_text(json.dumps({"schema_version": 1, "scenarios": [entry, alt]}))

        write_pair()
        with self.assertRaises(grpc.RpcError) as err:
            self.stub.ListSupported(lookup, **self.meta)
        self.assertEqual(err.exception.code(), grpc.StatusCode.FAILED_PRECONDITION)
        alt["stress_drivers"]["shock"]["default"] = False
        alt["base"]["timeline"]["end"] = "2026-03-01"
        write_pair()
        with self.assertRaises(grpc.RpcError) as err:
            self.stub.ListSupported(lookup, **self.meta)
        self.assertEqual(err.exception.code(), grpc.StatusCode.FAILED_PRECONDITION)
        alt["base"]["timeline"]["end"] = entry["base"]["timeline"]["end"]
        write_pair()
        cards = self.stub.ListSupported(lookup, **self.meta).scenarios
        self.assertEqual([(i.variant_group, i.variant_label) for i in cards], [("example", "I"), ("example", "II")])

    def test_unvetted_and_mutated_portfolio_are_rejected(self):
        with self.assertRaises(grpc.RpcError) as err:
            self.stub.RunScenario(self.request("unknown"), **self.meta)
        self.assertIs(err.exception.code(), grpc.StatusCode.NOT_FOUND)
        request = self.request()
        request.ClearField("portfolio_sha256")
        with self.assertRaises(grpc.RpcError) as err:
            self.stub.RunScenario(request, **self.meta)
        self.assertIs(err.exception.code(), grpc.StatusCode.INVALID_ARGUMENT)
        request.portfolio_sha256 = b"x" * 32
        with self.assertRaises(grpc.RpcError) as err:
            self.stub.RunScenario(request, **self.meta)
        self.assertIs(err.exception.code(), grpc.StatusCode.FAILED_PRECONDITION)
        self.portfolio.write_bytes(self.portfolio.read_bytes() + b"\n")
        with self.assertRaises(grpc.RpcError) as err:
            self.stub.RunScenario(self.request(), **self.meta)
        self.assertIs(err.exception.code(), grpc.StatusCode.FAILED_PRECONDITION)
        self.comparison.RunComparison.assert_not_called()

    def test_unexecutable_manifest_entry_is_not_advertised_or_forwarded(self):
        original = self.entry["modules"][0].copy()
        for patch in ({"history_start": "2026-02-26"},
                      {"modules": [{**original, "version": 2_147_483_648}]},
                      {"modules": [{**original, "version": True}]},
                      {"modules": [{**original, "id": "invalid module/id"}]}):
            with self.subTest(patch=patch):
                initial = self.entry.copy()
                self.entry.update(patch)
                self.save()
                self.entry = initial
                found = self.stub.ListSupported(pb.SupportedRequest(portfolio_snapshot_id="p1",
                                                                     portfolio_sha256=self.digest), **self.meta)
                self.assertFalse(found.scenarios)
                with self.assertRaises(grpc.RpcError) as err:
                    self.stub.RunScenario(self.request(), **self.meta)
                self.assertEqual(err.exception.code(), grpc.StatusCode.FAILED_PRECONDITION)
        self.comparison.RunComparison.assert_not_called()
        self.builder.Build.assert_not_called()

    def test_unreadable_archive_marks_saved_scenario_unavailable(self):
        self.entry["base"]["observed"] = {"brent": {"unit": "USD/bbl"}}
        self.entry["bindings"] = {"brent": {"dataset": "fred.brent_spot", "unit": "USD/bbl"}}
        self.save()
        self.market.CheckArchive.return_value = market_pb.ArchiveStatus(available=False)
        found = self.stub.ListSupported(pb.SupportedRequest(portfolio_snapshot_id="p1", portfolio_sha256=self.digest),
                                        **self.meta)
        self.assertEqual(self.market.CheckArchive.call_args.args[0].as_of, "2026-02-25")
        self.assertEqual([(i.scenario_id, i.available) for i in found.scenarios], [("vetted", False)])

    def test_saved_cutoff_pins_the_market_snapshot_with_observations_and_baselines(self):
        base = self.entry["base"]
        base["observed"] = {"brent": {"kind": "number", "unit": "USD/bbl"}}
        base["fields"]["base_brent"] = {"kind": "number", "unit": "USD/bbl"}
        base["drivers"]["base_brent"] = {"default": 1}
        self.entry["bindings"] = {"brent": {"dataset": "fred.brent_spot", "unit": "USD/bbl", "lags": [2]}}
        self.entry["market_baselines"] = {"brent": {"dataset": "fred.brent_spot", "unit": "USD/bbl",
                                                     "drivers": ["base_brent"], "max_age_days": 5}}
        self.entry["observation_as_of"] = "2026-02-24"
        self.save()
        digest = b"s" * 32
        self.market.CheckCoverage.return_value = market_pb.CoverageResult(
            snapshot_sha256=digest, baselines={"brent": {"day": "2026-02-24", "value": 70}})
        self.stub.RunScenario(self.request(), **self.meta)
        query = self.market.CheckCoverage.call_args.args[0]
        spec = self.comparison.RunComparison.call_args.args[0].market_inputs
        self.assertEqual((query.simulation_start, query.observation_as_of), ("2026-02-26", "2026-02-24"))
        self.assertEqual(query.bindings["brent"], spec.bindings["brent"])
        self.assertEqual(list(query.bindings["brent"].lags), [2])
        self.assertEqual(query.baselines["brent"], spec.baselines["brent"].binding)
        self.assertEqual((spec.observation_as_of, spec.expected_snapshot_sha256), (query.observation_as_of, digest))

    def test_market_baseline_binding_is_forwarded_without_archive_reads(self):
        base = self.entry["base"]
        base["fields"]["base_brent"] = {"kind": "number", "unit": "USD/bbl"}
        base["drivers"]["base_brent"] = {"default": 1}
        self.entry["market_baselines"] = {"brent": {"dataset": "fred.brent_spot", "unit": "USD/bbl",
                                                     "drivers": ["base_brent"], "max_age_days": 5}}
        self.save()
        self.stub.RunScenario(self.request(), **self.meta)
        spec = self.comparison.RunComparison.call_args.args[0]
        for branch in (spec.base.scenario_yaml, spec.stress_scenario_yaml):
            self.assertEqual(json.loads(branch)["drivers"]["base_brent"]["default"], 1)
        baseline = spec.market_inputs.baselines["brent"]
        self.assertEqual((baseline.binding.dataset, baseline.max_age_days, list(baseline.drivers)),
                         ("fred.brent_spot", 5, ["base_brent"]))
        self.market.PrepareSnapshot.assert_not_called()
