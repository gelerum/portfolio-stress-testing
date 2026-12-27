"""Simulation Service -> Engine real gRPC boundary with a pinned fake Registry."""

import hashlib
import json
from unittest.mock import Mock
from uuid import UUID, uuid4

import grpc
import psycopg
import pytest
from simulation_engine.server import create_server as create_engine

from t_simulation_service.server import create_server as create_simulation
from t_simulation_service.server import market_pb

registry_pb, _ = grpc.protos_and_services("module_registry/v1/registry.proto")
service_pb, service_rpc = grpc.protos_and_services("simulation_service/v1/simulation.proto")
report_pb, report_rpc = grpc.protos_and_services("result_delivery/v1/report.proto")
engine_pb, engine_rpc = grpc.protos_and_services("engine_rpc/v1/engine.proto")
scenario_pb, scenario_rpc = grpc.protos_and_services("scenario_agent/v1/scenario.proto")
AGENT, REGISTRY, ENGINE = "A" * 32, "R" * 32, "E" * 32


@pytest.mark.parametrize("use_market", [False, True])
def test_run_across_services_with_internal_risk(use_market):
    definition = {"inputs": {"factor": {"dataset": "fred.brent_spot", "kind": "number", "unit": "USD/bbl"}}
                             if use_market else {},
                  "outputs": {"portfolio_rub": {"op": "add", "args": [
        {"op": "current", "name": "base"}, {"op": "multiply", "args": [
            {"op": "literal", "value": 0}, {"op": "lag", "name": "portfolio_rub", "days": 1}]}]},
        "position_value_T": {"op": "current", "name": "base"}}}
    if use_market:
        definition["outputs"]["opening_brent"] = {"op": "observed", "name": "factor", "days": 1}
    yaml = json.dumps({"schema_version": "1", "id": "valuation", "version": 1,
                       "definition": definition}).encode()
    ref = registry_pb.ModuleRef(id="valuation", version=1, sha256=hashlib.sha256(yaml).digest())

    class Registry:
        status = registry_pb.DEVELOPER_APPROVED
        origin = None

        def Resolve(self, request, **kwargs):
            assert request.ref == ref
            assert kwargs["metadata"] == (("authorization", f"Bearer {REGISTRY}"),)
            if self.status == registry_pb.AUTO_VERIFIED and self.origin:
                assert request.run_id == self.origin
            return registry_pb.ModuleVersion(ref=ref, yaml=yaml, status=self.status)

    scenario = {"schema_version": "1", "timeline": {"start": "2026-01-10", "end": "2026-01-11"},
                "fields": {"base": {"kind": "number", "unit": "RUB"},
                           "portfolio_rub": {"kind": "number", "unit": "RUB"},
                           "position_value_T": {"kind": "number", "unit": "RUB"}},
                "drivers": {"base": {"default": 100, "periods": [{"start": "2026-01-11",
                                                              "end": "2026-01-11", "value": 90}]}},
                "initial": {"portfolio_rub": [100]}}
    snapshot = {"schema_version": "1", "version": "test", "cutoff": "2026-01-10T00:00:00Z",
                "series": {}}
    if use_market:
        scenario["observed"] = {"factor": {"kind": "number", "unit": "USD/bbl"}}
        scenario["fields"]["opening_brent"] = {"kind": "number", "unit": "USD/bbl"}
        snapshot["series"]["factor"] = {"dataset": "fred.brent_spot", "unit": "USD/bbl", "source": "fixture",
            "rows": [{"day": "2026-01-09", "available_at": snapshot["cutoff"], "value": 80, "revision": "1"}]}
    market = Mock()
    market.PrepareSnapshot.return_value = market_pb.SnapshotResult(snapshot_json=json.dumps(snapshot).encode(),
        baselines={"seed": market_pb.Baseline(day="2026-01-09", value=120, dataset="moex.close.T",
                                              source="fixture")})
    engine = create_engine(ENGINE)
    eport = engine.add_insecure_port("127.0.0.1:0")
    engine.start()
    try:
        with grpc.insecure_channel(f"127.0.0.1:{eport}") as echannel:
            registry = Registry()
            store = Mock()
            planner = Mock()
            store.save.return_value = True
            service = create_simulation(registry, engine_rpc.SimulationEngineStub(echannel),
                                        AGENT, REGISTRY, ENGINE, store=store, market=market,
                                        market_token="M" * 32, planner=planner, plan_token="P" * 32,
                                        gateway_token="G" * 32)
            sport = service.add_insecure_port("127.0.0.1:0")
            service.start()
            try:
                with grpc.insecure_channel(f"127.0.0.1:{sport}") as channel:
                    client = service_rpc.SimulationServiceStub(channel)
                    request = service_pb.RunRequest(
                        run_id=str(uuid4()), scenario_yaml=json.dumps(scenario).encode(),
                        modules=[ref], snapshot_json=json.dumps(snapshot).encode())
                    result = client.Run(request, metadata=(("authorization", f"Bearer {AGENT}"),), timeout=5)
                    assert [day.values["portfolio_rub"].number for day in result.days] == [100, 90]
                    assert result.HasField("worst_loss_from_initial")
                    assert abs(result.worst_loss_from_initial - 0.1) < 1e-12
                    try:
                        client.Run(request, timeout=5)
                    except grpc.RpcError as error:
                        assert error.code() == grpc.StatusCode.PERMISSION_DENIED
                    else:
                        raise AssertionError("missing agent capability was accepted")
                    comparison = report_rpc.ComparisonServiceStub(channel)
                    stress_yaml = request.scenario_yaml
                    scenario["drivers"]["base"].pop("periods")
                    request.scenario_yaml = json.dumps(scenario).encode()
                    comparison_request = report_pb.ComparisonRequest(
                        context=report_pb.ReportContext(run_id=request.run_id, scenario_id="fixture",
                            title="Fixture", portfolio_snapshot_id="p1", source="component test",
                            source_ids=["article:fixture"]),
                        base=request, stress_scenario_yaml=stress_yaml, tickers=["T"])
                    args = {"metadata": (("authorization", f"Bearer {AGENT}"),), "timeout": 5}
                    if use_market:
                        comparison_request.base.ClearField("snapshot_json")
                        comparison_request.market_inputs.history_start = "2022-01-01"
                        comparison_request.market_inputs.bindings["factor"].CopyFrom(
                            market_pb.Binding(dataset="fred.brent_spot", unit="USD/bbl"))
                        comparison_request.market_inputs.baselines["seed"].CopyFrom(report_pb.MarketBaseline(
                            binding=market_pb.Binding(dataset="moex.close.T", unit="RUB"),
                            max_age_days=5, initial=["portfolio_rub"]))
                    report = comparison.RunComparison(comparison_request, **args)
                    if use_market:
                        market.PrepareSnapshot.assert_called_once()
                        call = market.PrepareSnapshot.call_args
                        assert call.args[0].simulation_start == "2026-01-10"
                        assert call.args[0].baselines["seed"].dataset == "moex.close.T"
                        assert call.args[0].bindings["factor"].dataset == "fred.brent_spot"
                        assert list(call.args[0].bindings["factor"].lags) == [1]
                        assert call.kwargs["metadata"] == (("authorization", "Bearer " + "M" * 32),)
                    else:
                        market.PrepareSnapshot.assert_not_called()
                    assert [point.delta_rub for point in report.series] == [0, -10]
                    assert report.worst.date == "2026-01-11" and report.positions[0].delta_rub == -10
                    assert report.run_id == request.run_id
                    store.save.assert_called_once()
                    saved_id, payload = store.save.call_args.args
                    assert saved_id == UUID(report.run_id)
                    stored = report_pb.RunReport.FromString(payload)
                    assert stored.report == report
                    assert list(stored.context.source_ids) == ["article:fixture"]
                    if use_market:
                        assert list(stored.context.assumptions) == ["seed: moex.close.T (2026-01-09); fixture"]
                        assert stored.base.result.worst_loss_from_initial == pytest.approx(1 / 6)
                        assert stored.stress.result.worst_loss_from_initial == pytest.approx(0.25)
                    else:
                        assert stored.context == comparison_request.context
                    assert stored.base.result.snapshot_sha256 == stored.stress.result.snapshot_sha256
                    assert list(stored.base.modules) == list(stored.stress.modules) == [ref]
                    assert [row.values["portfolio_rub"].number for row in stored.base.result.days] == [100, 100]
                    assert [row.values["portfolio_rub"].number for row in stored.stress.result.days] == [100, 90]
                    store.get.return_value = payload
                    reader = report_rpc.ReportStoreStub(channel)
                    assert reader.GetReport(report_pb.ReportKey(run_id=report.run_id), **args) == stored

                    if use_market:
                        market.PrepareSnapshot.reset_mock()
                        comparison_request.market_inputs.bindings["unexpected"].dataset = "fred.brent_spot"
                        with pytest.raises(grpc.RpcError) as error:
                            comparison.RunComparison(comparison_request, **args)
                        assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT
                        market.PrepareSnapshot.assert_not_called()
                        del comparison_request.market_inputs.bindings["unexpected"]
                        comparison_request.market_inputs.bindings["factor"].unit = "RUB"
                        with pytest.raises(grpc.RpcError) as error:
                            comparison.RunComparison(comparison_request, **args)
                        assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT
                        market.PrepareSnapshot.assert_not_called()
                        comparison_request.market_inputs.bindings["factor"].unit = "USD/bbl"
                        market.PrepareSnapshot.return_value.baselines["seed"].day = "2026-01-02"
                        with pytest.raises(grpc.RpcError) as error:
                            comparison.RunComparison(comparison_request, **args)
                        assert error.value.code() == grpc.StatusCode.FAILED_PRECONDITION
                        market.PrepareSnapshot.return_value.baselines["seed"].day = "2026-01-09"
                        store.save.assert_called_once()
                    store.save.side_effect = psycopg.OperationalError("test database unavailable")
                    with pytest.raises(grpc.RpcError) as error:
                        comparison.RunComparison(comparison_request, **args)
                    assert error.value.code() == grpc.StatusCode.UNAVAILABLE
                    store.save.reset_mock()
                    registry.status = registry_pb.AUTO_VERIFIED
                    try:
                        comparison.RunComparison(comparison_request, **args)
                    except grpc.RpcError as error:
                        assert error.code() == grpc.StatusCode.FAILED_PRECONDITION
                    else:
                        raise AssertionError("comparison admitted a module not approved by a developer")
                    store.save.assert_not_called()
                    if use_market:
                        runner = scenario_rpc.ScenarioRunnerStub(channel)
                        digest = b"x" * 32
                        payload = b'{"id":"fixture","source_ids":["test:1"]}'
                        selection = scenario_pb.RunScenarioRequest(
                            scenario_id="rec-" + hashlib.sha256(digest + payload).hexdigest(),
                            portfolio_snapshot_id="p1", portfolio_sha256=digest, recommendation_json=payload)
                        with pytest.raises(grpc.RpcError) as error:
                            runner.RunScenario(selection, **args)
                        assert error.value.code() == grpc.StatusCode.PERMISSION_DENIED
                        planner.BuildScenario.assert_not_called()

                        token = (("authorization", "Bearer " + "G" * 32),)
                        custom = scenario_pb.RunScenarioRequest(portfolio_snapshot_id="p1", portfolio_sha256=b"x" * 32,
                                                                custom_description="Эскалация США и Ирана")
                        class MissingParameters(grpc.RpcError):
                            def code(self):
                                return grpc.StatusCode.INVALID_ARGUMENT

                            def details(self):
                                return "custom_needs_parameters"

                        planner.BuildScenario.side_effect = MissingParameters()
                        with pytest.raises(grpc.RpcError) as error:
                            runner.RunScenario(custom, metadata=token, timeout=5)
                        assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT
                        assert error.value.details() == "custom_needs_parameters"
                        store.save.assert_not_called()
                        newly_generated = False
                        plan_payload = payload + b" "

                        def build(request, **kwargs):
                            assert request.selection == selection
                            assert kwargs["metadata"] == (("authorization", "Bearer " + "P" * 32),)
                            prepared = report_pb.ComparisonRequest()
                            prepared.CopyFrom(comparison_request)
                            prepared.context.run_id = prepared.base.run_id = request.run_id
                            prepared.context.portfolio_sha256 = selection.portfolio_sha256
                            prepared.context.scenario_id = selection.scenario_id
                            prepared.context.selected_recommendation_json = plan_payload
                            if newly_generated:
                                registry.origin = request.run_id
                            qualification = report_pb.ModuleQualification(ref=ref, review_id="recorded")
                            return report_pb.PlannedScenario(comparison=prepared,
                                                             generated=[qualification] if newly_generated else [])

                        planner.BuildScenario.side_effect = build
                        with pytest.raises(grpc.RpcError) as error:
                            runner.RunScenario(selection, metadata=token, timeout=5)
                        assert error.value.code() == grpc.StatusCode.INTERNAL
                        store.save.assert_not_called()
                        plan_payload = payload
                        with pytest.raises(grpc.RpcError) as error:
                            runner.RunScenario(selection, metadata=token, timeout=5)
                        assert error.value.code() == grpc.StatusCode.FAILED_PRECONDITION
                        store.save.assert_not_called()
                        newly_generated = True
                        store.save.side_effect = None
                        registry.status = registry_pb.UNVERIFIED
                        with pytest.raises(grpc.RpcError) as error:
                            runner.RunScenario(selection, metadata=token, timeout=5)
                        assert error.value.code() == grpc.StatusCode.FAILED_PRECONDITION
                        store.save.assert_not_called()
                        registry.status = registry_pb.AUTO_VERIFIED
                        started = runner.RunScenario(selection, metadata=token, timeout=5)
                        assert started.run_id == planner.BuildScenario.call_args.args[0].run_id
                        assert started.run_id == registry.origin
                        assert started.run_id != request.run_id
                        store.save.assert_called_once()
                        data = report_pb.RunReport.FromString(store.save.call_args.args[1])
                        assert data.context.selected_recommendation_json == selection.recommendation_json
                        assert list(data.base.modules) == list(data.stress.modules) == [ref]
                        assert list(data.context.generated_modules) == [
                            report_pb.ModuleQualification(ref=ref, review_id="recorded")]
                        assert started.HasField("passport")
                        store.get.return_value = data.SerializeToString(deterministic=True)
                        saved_request = scenario_pb.SavedReportRequest(run_id=started.run_id,
                                                                       portfolio_sha256=selection.portfolio_sha256)
                        assert runner.GetSavedReport(saved_request, metadata=token, timeout=5) == started
                        saved_request.portfolio_sha256 = b"z" * 32
                        with pytest.raises(grpc.RpcError) as error:
                            runner.GetSavedReport(saved_request, metadata=token, timeout=5)
                        assert error.value.code() == grpc.StatusCode.NOT_FOUND
                        store.save.assert_called_once()

                        # A selected horizon must be honored by both the planner and the real Engine.
                        registry.status = registry_pb.DEVELOPER_APPROVED
                        dated = scenario_pb.RunScenarioRequest(scenario_id='fixture', portfolio_snapshot_id='p1',
                                                               portfolio_sha256=digest, end_date='2026-01-10')
                        shortened = False

                        def build_dated(job, **kwargs):
                            assert job.selection == dated
                            prepared = report_pb.ComparisonRequest()
                            prepared.CopyFrom(comparison_request)
                            prepared.context.run_id = prepared.base.run_id = job.run_id
                            if shortened:
                                def prefix(payload):
                                    spec = json.loads(payload)
                                    spec['timeline']['end'] = dated.end_date
                                    spec['drivers']['base'].pop('periods', None)
                                    return json.dumps(spec).encode()
                                prepared.base.scenario_yaml = prefix(prepared.base.scenario_yaml)
                                prepared.stress_scenario_yaml = prefix(prepared.stress_scenario_yaml)
                            return report_pb.PlannedScenario(comparison=prepared)

                        planner.BuildScenario.side_effect = build_dated
                        store.save.reset_mock()
                        with pytest.raises(grpc.RpcError) as error:
                            runner.RunScenario(dated, metadata=token, timeout=5)
                        assert error.value.code() == grpc.StatusCode.INTERNAL
                        store.save.assert_not_called()
                        shortened = True
                        dated_report = runner.RunScenario(dated, metadata=token, timeout=5)
                        assert [point.date for point in dated_report.series] == [dated.end_date]
                        assert dated_report.series[0].delta_rub == 0
                        store.save.assert_called_once()
            finally:
                service.stop(grace=0).wait()
    finally:
        engine.stop(grace=0).wait()
