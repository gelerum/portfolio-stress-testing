"""Isolated real planner/engine RPC, serialized report store fixture and Gateway adapter."""

import hashlib
import json
import os
from contextlib import ExitStack
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import Mock
from uuid import UUID, uuid4

import grpc
import pytest
from gateway import AgentRejected, ScenarioClient
from probe_geopolitical_scenarios import (
    COHORTS,
    SCENARIOS,
    check_saved,
    check_tanker_control,
    parse_scenarios,
)
from scenario_workflow import (
    BOSPORUS_RESTRICTION,
    EU_LNG_CONTRACTS,
    GULF_PREMIUM,
    OPEC_QUOTA_SEQUENCE,
    PANAMA_CONTRACTS,
    ScenarioAgent,
)
from scenario_workflow import create_server as create_planner
from simulation_engine.server import create_server as create_engine
from t_simulation_service.report_store import ReportStore
from t_simulation_service.server import (
    SimulationService,
    engine_rpc,
    registry_pb,
    report_pb,
)
from t_simulation_service.server import create_server as create_simulation
from tanker_flow_intake import (
    HORMUZ_INSURANCE,
    MODULE_ID,
    MODULE_SHA256,
    PARAMETER_EXAMPLE,
)


def test_typed_input_does_not_accept_implicit_zero_wrong_basis_or_mixed_scope():
    prepared = report_pb.PlannedScenario(non_portfolio_plan=report_pb.NonPortfolioPlan(no_module=True,
        uncovered_effects=[report_pb.PORTFOLIO_VALUATION, report_pb.MARKET_REACTION],
        stated_transfers=report_pb.StatedTransferInputs(days_before_suspension=7, basis=report_pb.SUPPLIED_IN_TEXT)))
    with pytest.raises(ValueError):
        SimulationService._nonportfolio_inputs(prepared)
    spec = prepared.non_portfolio_plan.stated_transfers
    spec.completed_transfers = 0
    spec.basis = report_pb.VERIFIED_REFERENCE
    with pytest.raises(ValueError):
        SimulationService._nonportfolio_inputs(prepared)
    spec.basis = report_pb.SUPPLIED_IN_TEXT
    assert SimulationService._nonportfolio_inputs(prepared).stated_transfers.completed_transfers == 0
    old = prepared.comparison.context.stated_transfers
    old.window_days, old.completed_transfers = 7, 0
    with pytest.raises(ValueError):
        SimulationService._nonportfolio_inputs(prepared)
    prepared.ClearField("non_portfolio_plan")
    assert SimulationService._nonportfolio_inputs(prepared).stated_transfers == old


@pytest.mark.parametrize("postgres", [False, True], ids=["store_fixture", "postgres"])
def test_tanker_workflow_admission_and_saved_physical_report(tmp_path, postgres):
    if postgres and not os.getenv("TEST_RUN_JOBS_DSN"):
        pytest.skip("isolated PostgreSQL smoke environment not configured")
    portfolio, manifest = tmp_path / "portfolio.json", tmp_path / "manifest.json"
    raw = json.dumps({"portfolio_snapshot_id": "fixture", "synthetic_holdings": True,
                      "valuation_currency": "RUB", "as_of": "2026-11-28T00:00:00Z", "total_positions_value": "150",
                      "positions": [{"ticker": "SBER", "instrument_uid": "demo-sber", "instrument_type": "share",
                                     "quantity_unit": "security", "quantity": "1",
                                     "position_value_in_valuation_currency": "150"}]}).encode()
    portfolio.write_bytes(raw)
    manifest.write_text('{"schema_version":1,"scenarios":[]}', encoding="utf-8")
    digest = hashlib.sha256(raw).digest()
    root = Path(__file__).resolve().parents[1]
    module = (root / "services/module-registry/modules/base" / f"{MODULE_ID}.v1.yaml").read_bytes()
    ref = registry_pb.ModuleRef(id=MODULE_ID, version=1, sha256=bytes.fromhex(MODULE_SHA256))
    registry, market, llm, store = Mock(), Mock(), Mock(), Mock()
    payloads = {}
    store.save.side_effect = lambda ident, payload: payloads.setdefault(ident, payload) is payload
    store.get.side_effect = payloads.get
    if postgres:
        store = ReportStore("smoke-local-only")
        store.initialize()
    status = registry_pb.AUTO_VERIFIED

    def resolve(req, **_):
        assert req.ref == ref
        return registry_pb.ModuleVersion(ref=ref, status=status, yaml=module)

    registry.Resolve.side_effect = resolve
    with ExitStack() as cleanup:
        def serve(server):
            port = server.add_insecure_port("127.0.0.1:0")
            server.start()
            cleanup.callback(lambda: server.stop(0).wait())
            return cleanup.enter_context(grpc.insecure_channel(f"127.0.0.1:{port}"))

        engine = serve(create_engine("E" * 32))
        agent = ScenarioAgent(None, portfolio, manifest, "A" * 32, "S" * 32,
            market=market, probe_token="M" * 32, plan_token="P" * 32,
            planner=llm, registry=registry, registry_token="R" * 32)
        planner = create_planner(agent)
        planner_channel = serve(planner)
        reports = grpc.services("result_delivery/v1/report.proto")
        workers = []
        service = serve(create_simulation(registry, engine_rpc.SimulationEngineStub(engine),
            "S" * 32, "R" * 32, "E" * 32, store=store, planner=reports.ScenarioPlannerStub(planner_channel),
            plan_token="P" * 32, gateway_token="G" * 32, workers=workers if postgres else None))

        def stop_workers():
            for worker in workers:
                worker.stop.set()
                for thread in worker.threads:
                    thread.join(timeout=6)

        cleanup.callback(stop_workers)
        client = ScenarioClient(planner_channel, "A" * 32, runner_channel=service, runner_token="G" * 32)
        agent.auto_parameters = False
        with pytest.raises(AgentRejected) as explicit_required:
            client.run("", "fixture", digest, description=HORMUZ_INSURANCE)
        assert explicit_required.value.code == "planning_gap" and "базовый танкерный объём" in explicit_required.value.detail
        agent.auto_parameters = True
        with pytest.raises(AgentRejected) as awaiting_approval:
            client.run("", "fixture", digest, description=HORMUZ_INSURANCE + "\n" + PARAMETER_EXAMPLE)
        assert awaiting_approval.value.code == "planning_gap" and "ожидает допуска" in awaiting_approval.value.detail
        if not postgres:
            assert not payloads
        status = registry_pb.DEVELOPER_APPROVED  # Test fixture only; no real Registry status change.
        description = HORMUZ_INSURANCE + "\n" + PARAMETER_EXAMPLE
        result = client.run("", "fixture", digest, description=description)
        assert result["tankerFlow"]["lostMillionBbl"] == 46.5
        assert len(result["tankerFlow"]["days"]) == 31
        assert result["series"] == [] and "currency" not in result and "end" not in result
        assert result["coverage"]["modeledPositions"] == 0
        assert result["passport"]["selectionReason"] == description
        assert result["passport"]["modules"][0]["sha256"] == MODULE_SHA256
        assert check_tanker_control({"state": "partial", "description": description,
                                     "report": {**result, "scope": "tanker_flow"}}, "2027-01")
        if not postgres:
            assert len(payloads) == 1 and UUID(result["runId"]) in payloads
        assert client.saved(result["runId"], digest, result["reportReceipt"])["tankerFlow"] == result["tankerFlow"]
        saved = report_pb.RunReport.FromString(store.get(UUID(result["runId"])))
        assert not saved.report.series and not saved.report.positions and not saved.report.HasField("worst")
        with pytest.raises(grpc.RpcError) as direct:
            reports.ComparisonServiceStub(service).RunComparison(report_pb.ComparisonRequest(context=saved.context),
                metadata=(("authorization", "Bearer " + "S" * 32),), timeout=5)
        assert direct.value.code() == grpc.StatusCode.INVALID_ARGUMENT
        assert "requires the scenario planner" in direct.value.details()
        rows = dict(parse_scenarios(SCENARIOS.read_text(encoding="utf-8")))
        transfer_text = rows[15]
        registry.Resolve.reset_mock()
        stated = client.run("", "fixture", digest, description=transfer_text)
        assert stated["statedTransfers"] == {"windowDays": 7, "completedTransfers": 0}
        assert stated["series"] == stated["positions"] == []
        assert not {"currency", "end", "startDate", "endDate"} & stated.keys()
        assert stated["passport"]["selectionReason"] == transfer_text
        assert not stated["passport"]["modules"]
        reread = client.saved(stated["runId"], digest, stated["reportReceipt"])
        assert reread["statedTransfers"] == stated["statedTransfers"]
        fetched = report_pb.RunReport.FromString(store.get(UUID(stated["runId"])))
        assert not fetched.HasField("base") and not fetched.HasField("stress")
        assert not fetched.context.HasField("stated_transfers")
        assert fetched.non_portfolio_plan.stated_transfers.HasField("completed_transfers")
        assert fetched.non_portfolio_plan.stated_transfers.basis == report_pb.SUPPLIED_IN_TEXT
        registry.Resolve.assert_not_called()
        with pytest.raises(grpc.RpcError) as direct_stated:
            injected = report_pb.ReportContext(run_id=stated["runId"], stated_transfers=fetched.report.stated_transfers)
            reports.ComparisonServiceStub(service).RunComparison(report_pb.ComparisonRequest(context=injected),
                metadata=(("authorization", "Bearer " + "S" * 32),), timeout=5)
        assert direct_stated.value.code() == grpc.StatusCode.INVALID_ARGUMENT
        auto = client.run("", "fixture", digest, description=rows[6])
        sweep = auto["tankerSensitivity"]
        assert sweep["parameterBasis"] == "agent_illustrative" and sweep["months"] == 1
        assert [p["lostBpsOfBaseline"] for p in sweep["points"]] == [250, 625, 1250, 500, 1250, 2500, 750, 1875, 3750]
        assert auto["passport"]["selectionReason"] == rows[6] and not auto["passport"]["modules"]
        assert not {"currency", "end", "startDate", "endDate", "tankerFlow"} & auto.keys()
        assert auto["coverage"]["modeledPositions"] == 0
        assert client.saved(auto["runId"], digest, auto["reportReceipt"])["tankerSensitivity"] == sweep
        audited = report_pb.RunReport.FromString(store.get(UUID(auto["runId"])))
        assert audited.non_portfolio_plan.tanker_sensitivity.grid_basis == report_pb.AGENT_ILLUSTRATIVE
        assert not audited.context.HasField("tanker_sensitivity")
        registry.Resolve.assert_not_called()
        llm.propose.assert_not_called()
        market.CheckCoverage.assert_not_called()

        # All original texts actually traverse Gateway's RPC client and the real
        # Scenario Agent. This is a conservative planner fixture, not a live LLM
        # acceptance run or an expectation that any of these must always refuse.
        llm.propose.return_value = {
            "model": "unavailable", "event": "Условие проверочного сценария.",
            "factor": "Канал требует проверки.", "effect": "Не задан.",
            "missing_link": "Нет проверенного перехода к численному эффекту.",
            "limitations": "Фикстура без рыночной оценки.",
        }
        market_pb = grpc.protos("market_data/v1/market.proto")
        dataset = "eia.maghreb_europe.reference_capacity"
        market.ReferenceCapacity.return_value = market_pb.ReferenceCapacityResult(dataset=dataset, as_of="2026-11-27",
            editions=[market_pb.CapacityEdition(edition_date=edition, bcf_per_year=value,
                source_url=f"https://www.eia.gov/international/{edition}.pdf", source_table=table,
                sha256=digit * 64, available_from="2026-11-26")
                for edition, value, table, digit in (("2025-06-05", 359, 4, "a"), ("2023-03-02", 424, 6, "b"))])
        if postgres:
            class Pending(grpc.RpcError):
                def code(self):
                    return grpc.StatusCode.UNAVAILABLE

                def details(self):
                    return "market_data_recovery_pending"

            market.ReferenceCapacity.side_effect = [Pending(), market.ReferenceCapacity.return_value]
            submitted = client.submit(str(uuid4()), "", "fixture", digest, description=rows[11])
            run_id, receipt = submitted["runId"], submitted["reportReceipt"]
            deadline = monotonic() + 20
            observed_pending = False
            while True:
                state = client.run_status(run_id, digest, receipt)
                observed_pending |= state.get("code") == "market_data_recovery_pending"
                if state["state"] in ("partial", "failed", "blocked", "complete"):
                    break
                assert monotonic() < deadline, state
                sleep(0.1)
            assert state["state"] == "partial" and observed_pending, state
            assert market.ReferenceCapacity.call_count == 2
            gas = {**client.saved(run_id, digest, receipt), "reportReceipt": receipt}
        else:
            gas = client.run("", "fixture", digest, description=rows[11])
        assert gas["gasCapacity"]["volumeBcm"] == [2.54, 3.0]
        assert gas["passport"]["selectionReason"] == rows[11]
        assert gas["passport"]["marketCutoff"] == "2026-11-27"
        audited = report_pb.RunReport.FromString(store.get(UUID(gas["runId"])))
        assert audited.non_portfolio_plan.gas_capacity.rating_basis == report_pb.VERIFIED_REFERENCE
        assert not audited.context.HasField("gas_capacity")
        assert not {"currency", "end", "startDate", "endDate"} & gas.keys()
        assert client.saved(gas["runId"], digest, gas["reportReceipt"])["gasCapacity"] == gas["gasCapacity"]
        assert market.ReferenceCapacity.call_args.args[0] == market_pb.ReferenceCapacityRequest(
            dataset=dataset, as_of="2026-11-27")
        cost = client.run("", "fixture", digest, description=rows[5])
        saved_cost = client.saved(cost["runId"], digest, cost["reportReceipt"])["fixedBaseCost"]
        assert saved_cost == cost["fixedBaseCost"]
        assert saved_cost["parameterBasis"] == "agent_illustrative" and saved_cost["exposureUnits"] == 1_000_000
        assert [p["savingsUnits"] for p in saved_cost["points"]] == [500, 1000, 2500]
        assert cost["passport"]["selectionReason"] == rows[5] and not cost["positions"] and not cost["series"]
        assert GULF_PREMIUM.fullmatch("Израиль и Иран договариваются о прекращении огня. "
            "Страхование судов в Персидском заливе дешевеет, но ограничения на экспорт иранской нефти сохраняются.")
        assert not GULF_PREMIUM.fullmatch(rows[5].replace("снижаются", "не снижаются"))
        assert not GULF_PREMIUM.fullmatch(rows[5].replace("остаются", "отменены"))
        for number, channel, grid in ((9, "OPEC_PLUS_QUOTA_REDUCTION", (1, 3, 5)),
                                      (10, "BOSPORUS_OIL_TANKER_FLOW", (5, 15, 30)),
                                      (12, "EU_RUSSIAN_LNG_CONTRACT_ELIGIBILITY", (25, 50, 75)),
                                      (14, "PANAMA_CONTRACT_RETURN_ELIGIBILITY", (25, 50, 75))):
            current = client.run("", "fixture", digest, description=rows[number])
            quantity = current["scopedQuantity"]
            if number == 9:
                assert quantity["relativeStart"] == "one_month_after_relief" and "months" not in quantity
            elif number == 12:
                assert quantity["relativeEnd"] == "end_of_next_winter" and "months" not in quantity
            else:
                assert quantity["months"] == 3 and "relativeEnd" not in quantity
            assert quantity["parameterBasis"] == "agent_illustrative"
            assert quantity["channel"] == channel
            assert quantity["points"] == [{"restrictedPct": n, "notRestrictedByThisMeasurePct": 100 - n} for n in grid]
            assert client.saved(current["runId"], digest, current["reportReceipt"])["scopedQuantity"] == quantity
            assert current["passport"]["selectionReason"] == rows[number]
            assert not current["positions"] and not current["series"] and "currency" not in current
        assert BOSPORUS_RESTRICTION.fullmatch("Из-за новых требований безопасности Турция ограничивает проход нефтяных "
            "танкеров через Босфор на три месяца. Контейнеров ограничения не касаются.")
        assert not BOSPORUS_RESTRICTION.fullmatch(rows[10].replace("без ограничений", "с ограничениями"))
        assert not BOSPORUS_RESTRICTION.fullmatch(rows[10].replace("Босфор", "Дарданеллы"))
        assert PANAMA_CONTRACTS.fullmatch("Ограничения на проход через Панамский канал сняты. Возврат прежних маршрутов "
            "задерживают действующие ещё квартал контракты на обходные рейсы.")
        assert not PANAMA_CONTRACTS.fullmatch(rows[14].replace("заключены ещё на квартал", "уже истекли"))
        assert EU_LNG_CONTRACTS.fullmatch("Евросоюз запрещает заключать новые контракты на российский СПГ, однако позволяет "
            "исполнять действующие до конца следующей зимы.")
        assert not EU_LNG_CONTRACTS.fullmatch(rows[12].replace("разрешает", "не разрешает"))
        assert not EU_LNG_CONTRACTS.fullmatch(rows[12].replace("новые контракты", "все контракты"))
        assert not OPEC_QUOTA_SEQUENCE.fullmatch(rows[9].replace("через месяц", "одновременно"))
        assert not OPEC_QUOTA_SEQUENCE.fullmatch(rows[9].replace("квоты", "фактическую добычу"))
        conditional_cases = (
            ("Банк России рассматривает повышение антициклической надбавки к капиталу банков.",
             "BANK_CAPITAL_BUFFER", [-.25, -.5, -1]),
            ("ЕС расширяет ограничения на российский СПГ по долгосрочным контрактам с 1 января 2027 года.",
             "LNG_REPLACEMENT_MARGIN", [25, 50, 75, 100]),
            ("Условная смена руководства Ирана до конца марта.", "BRENT_PRICE_INDEX", [90, 95, 105, 110]),
            ("Мигель Диас-Канель условно покидает пост следующим среди лидеров.", "CONTRACT_PAYMENT", [50, 75, 100]),
        )
        issued_cards = (
            ("Антициклическая надбавка к капиталу банков", "Размер надбавки влияет на требования к капиталу банков.",
             "Банк России может в начале 2027 года рассмотреть повышение надбавки."),
            ("Ограничения ЕС на импорт российского СПГ", "Для НОВАТЭКа ограничения затрагивают сбыт.",
             "Ограничения распространяются на долгосрочные контракты с 1 января 2027 года."),
            ("Смена руководства Ирана до конца марта", "Гипотеза рынка Polymarket", ""),
            ("Уход Мигеля Диас-Канеля с поста", "Гипотеза рынка Polymarket", ""),
        )
        for (description, channel, values), (title, card_description, card_context) in zip(conditional_cases, issued_cards, strict=True):
            evidence = json.dumps({"title": title, "description": card_description, "kind": "global", "event_context": card_context,
                                   "source_ids": ["test-source"], "assumptions": []}).encode()
            scenario_id = "rec-" + hashlib.sha256(digest + evidence).hexdigest()
            for selected_id, options in ((scenario_id, {"recommendation": evidence}), ("", {"description": description})):
                current = client.run(selected_id, "fixture", digest, **options)
                report = client.saved(current["runId"], digest, current["reportReceipt"])
                assert report["conditionalMetric"]["channel"] == channel
                assert [point["value"] for point in report["conditionalMetric"]["points"]] == values
                assert report["passport"]["selectionReason"] == (card_description if selected_id else description)
                assert report["passport"]["sourceIds"] == (["test-source"] if selected_id else [])
                if selected_id:
                    assert f"Исходная карточка: {title}" in report["passport"]["scenarioAssumptions"]
                    if card_context:
                        assert f"Исходный контекст карточки: {card_context}" in report["passport"]["scenarioAssumptions"]
                assert not report["series"] and not report["positions"] and "currency" not in report
        for number in COHORTS:
            report = client.run("", "fixture", digest, description=rows[number])
            saved = client.saved(report["runId"], digest, report["reportReceipt"])
            assert check_saved(saved, report["runId"], number, rows[number])["inputBasis"] == "agent_illustrative"
            assert saved["cohortSensitivity"] == report["cohortSensitivity"]
        for number, altered in ((2, rows[2].replace("но не для пассажиров", "и пассажиров")),
                                (4, rows[4].replace("сохраняются", "отменяются")),
                                (13, rows[13].replace("отменяет", "продлевает"))):
            before = llm.propose.call_count
            with pytest.raises(AgentRejected) as refused:
                client.run("", "fixture", digest, description=altered)
            assert refused.value.code == "planning_gap", number
            assert llm.propose.call_count == before + 1
            assert llm.propose.call_args.args[0]["description"] == altered
        assert list(rows) == list(range(1, 16))
        registry.Resolve.assert_not_called()
        market.CheckCoverage.assert_not_called()
        if not postgres:
            assert len(payloads) == 24  # All originals, one control and eight translations.
