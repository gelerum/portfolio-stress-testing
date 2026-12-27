import hashlib
import json
import os
from copy import deepcopy
from decimal import Decimal
from time import monotonic, sleep
from uuid import uuid4

import grpc
import pytest
from simulation_engine.server import create_server as create_engine

from t_simulation_service.decision import _execution, compare_decisions
from t_simulation_service.report_store import ReportStore
from t_simulation_service.server import create_server, market_pb, report_pb, report_rpc

registry_pb = grpc.protos("module_registry/v1/registry.proto")
engine_rpc = grpc.services("engine_rpc/v1/engine.proto")
scenario_pb, scenario_rpc = grpc.protos_and_services("scenario_agent/v1/scenario.proto")
SERVICE = ("A" * 32, "R" * 32, "E" * 32)
MARK = "2026-01-09"


@pytest.mark.parametrize(('other_mark', 'executes'), [(401_246, False), (401_247, True), (401_248, True)])
def test_exact_sell_lot_boundary(other_mark, executes):
    spec = report_pb.RebalanceSpec(sell_ticker='SELL', buy_ticker='BUY', target_weight_bp=1894, sell_lot=1, buy_lot=1)
    initial = {'SELL': Decimal(1), 'OTHER': Decimal(1), 'BUY': Decimal(0)}
    marks = {'SELL': Decimal(95647), 'OTHER': Decimal(other_mark), 'BUY': Decimal(1000)}
    execution = _execution(spec, initial, marks, 100)
    actual = {row.ticker: row.shares for row in execution.positions}
    assert actual == {'SELL': 0 if executes else 1, 'OTHER': 1, 'BUY': 93 if executes else 0}
    assert execution.status == ('partial' if executes else 'skipped')
    assert execution.fees_rub == (1886.47 if executes else 0)
    assert execution.cash_rub == (760.53 if executes else 0)


def current(name):
    return {"op": "current", "name": name}


def product(ticker):
    return {"op": "multiply", "args": [current("asset_price_" + ticker), current("quantity_" + ticker)]}


def with_seed(driver, ticker):
    return {
        "op": "add",
        "args": [
            current(driver),
            {
                "op": "multiply",
                "args": [
                    {"op": "literal", "value": 0},
                    {"op": "lag", "name": f"asset_price_{ticker}", "days": 1},
                ],
            },
        ],
    }


@pytest.fixture
def plan():
    definition = {
        "inputs": {},
        "outputs": {
            "asset_price_OIL": with_seed("oil", "OIL"),
            "asset_price_FUND": with_seed("fund", "FUND"),
            "position_value_OIL": product("OIL"),
            "portfolio_rub": {"op": "add", "args": [product("OIL"), product("FUND")]},
        },
    }
    yaml = json.dumps(
        {"schema_version": "1", "id": "valuation", "version": 1, "definition": definition}
    ).encode()
    ref = registry_pb.ModuleRef(id="valuation", version=1, sha256=hashlib.sha256(yaml).digest())
    fields = {
        name: {"kind": "number", "unit": unit}
        for unit, names in (
            ("share", ["quantity_OIL", "quantity_FUND"]),
            ("RUB/share", ["oil", "fund", "asset_price_OIL", "asset_price_FUND"]),
            ("RUB", ["portfolio_rub", "position_value_OIL"]),
        )
        for name in names
    }
    base = {
        "schema_version": "1",
        "fields": fields,
        "timeline": {"start": "2026-01-10", "end": "2026-01-11"},
        "drivers": {
            k: {"default": v}
            for k, v in [("quantity_OIL", 100), ("quantity_FUND", 0), ("oil", 100), ("fund", 100)]
        },
        "initial": {"asset_price_OIL": [100], "asset_price_FUND": [100]},
    }
    stress = deepcopy(base)
    stress["drivers"]["oil"]["periods"] = [{"start": "2026-01-11", "end": "2026-01-11", "value": 70}]
    result = report_pb.ComparisonRequest(
        context=report_pb.ReportContext(
            run_id=str(uuid4()),
            scenario_id="fixture",
            title="Test only",
            portfolio_snapshot_id="synthetic",
            source="fixture",
        ),
        tickers=["OIL"],
        base={"scenario_yaml": json.dumps(base).encode(), "modules": [ref]},
        stress_scenario_yaml=json.dumps(stress).encode(),
        rebalance={
            "sell_ticker": "OIL",
            "buy_ticker": "FUND",
            "target_weight_bp": 2000,
            "fee_bp": 10,
            "sell_lot": 1,
            "buy_lot": 1,
        },
        market_inputs={"history_start": "2026-01-01"},
    )
    result.base.run_id = result.context.run_id
    for ticker in ("OIL", "FUND"):
        result.market_inputs.baselines[ticker].CopyFrom(
            report_pb.MarketBaseline(
                binding={"dataset": f"moex.close.{ticker}", "unit": "RUB/share"},
                max_age_days=7,
                initial=[f"asset_price_{ticker}"],
            )
        )
    return result, ref, yaml


class MemoryStore:
    def __init__(self):
        self.rows = {}

    def save(self, key, payload):
        self.rows[key] = payload
        return True

    def get(self, key):
        return self.rows.get(key)


@pytest.mark.parametrize("storage", ["memory", "postgres"])
def test_decision_rpc_persist_before_response_and_read_after_restart(plan, storage):
    if storage == "postgres" and not os.getenv("DECISION_TEST_PG_PASSWORD"):
        pytest.skip("set DECISION_TEST_PG_PASSWORD with libpq settings for an isolated test database")
    store = MemoryStore() if storage == "memory" else ReportStore(os.environ["DECISION_TEST_PG_PASSWORD"])
    if storage == "postgres":
        store.initialize()
    request, ref, yaml = plan
    selection = {
        "scenario_id": request.context.scenario_id,
        "portfolio_snapshot_id": request.context.portfolio_snapshot_id,
        "portfolio_sha256": b"1" * 32,
    }
    auth = {"metadata": (("authorization", "Bearer " + "G" * 32),), "timeout": 5}
    report_auth = {"metadata": (("authorization", "Bearer " + SERVICE[0]),), "timeout": 5}

    class Registry:
        def Resolve(self, query, **_):
            assert query.ref == ref
            return registry_pb.ModuleVersion(ref=ref, yaml=yaml, status=registry_pb.DEVELOPER_APPROVED)

    class Market:
        def __init__(self):
            self.calls = 0
            self.dates = [MARK, MARK]

        def PrepareSnapshot(self, query, **_):
            self.calls += 1
            return market_pb.SnapshotResult(
                snapshot_json=json.dumps(
                    {
                        "schema_version": "1",
                        "version": "fixture",
                        "cutoff": "2026-01-10T00:00:00Z",
                        "series": {},
                    }
                ).encode(),
                baselines={
                    t: market_pb.Baseline(
                        day=day, dataset=query.baselines[t].dataset, source="fixture", value=100
                    )
                    for t, day in zip(("OIL", "FUND"), self.dates, strict=True)
                },
            )

    class Planner:
        def BuildScenario(self, query, **_):
            assert query.selection.scenario_id == "fixture"
            request.base.run_id = request.context.run_id = query.run_id
            return report_pb.PlannedScenario(comparison=request)

    market = Market()
    engine = create_engine(SERVICE[2])
    port = engine.add_insecure_port("127.0.0.1:0")
    engine.start()
    try:
        with grpc.insecure_channel(f"127.0.0.1:{port}") as engine_channel:

            def call(fn, backing, *, run_workers=False):
                workers = []
                server = create_server(
                    Registry(),
                    engine_rpc.SimulationEngineStub(engine_channel),
                    *SERVICE,
                    store=backing,
                    market=market,
                    market_token="M" * 32,
                    planner=Planner(),
                    plan_token="P" * 32,
                    gateway_token="G" * 32,
                    workers=workers if run_workers else None,
                )
                service_port = server.add_insecure_port("127.0.0.1:0")
                server.start()
                try:
                    with grpc.insecure_channel(f"127.0.0.1:{service_port}") as channel:
                        return fn(channel)
                finally:
                    for worker in workers:
                        worker.stop.set()
                        for thread in worker.threads:
                            thread.join(5)
                    server.stop(0).wait()

            request_type = scenario_pb.RunScenarioRequest
            response = call(
                lambda ch: scenario_rpc.ScenarioRunnerStub(ch).RunScenario(request_type(**selection), **auth),
                store,
            )
            assert market.calls == 1
            d = response.decision
            assert d.mark_date == MARK
            assert d.execution.status == "partial"
            assert d.execution.fees_rub == pytest.approx(3.9)
            assert d.execution.cash_rub == pytest.approx(96.1)
            assert d.base.series[-1].delta_rub == pytest.approx(-3.9)
            assert d.stress.series[-1].delta_rub == pytest.approx(596.1)
            assert d.stress.worst.date == "2026-01-10"
            assert d.stress.hold_drawdown_pct == pytest.approx(30)
            assert d.stress.rebalance_drawdown_pct == pytest.approx(24.039)
            assert [(cell.fee_bp, cell.amplitude_pct) for cell in d.sensitivity] == [
                (fee, amplitude) for fee in (0, 10, 40, 100) for amplitude in (0, 25, 50, 100)
            ]
            assert sum(
                p.delta_rub for p in d.stress.worst_positions
            ) + d.stress.worst_cash_rub == pytest.approx(d.stress.worst.delta_rub)
            for cell in d.sensitivity:
                if cell.amplitude_pct == 0:
                    assert cell.base_end_delta_rub == cell.stress_end_delta_rub == cell.stress_worst_delta_rub
                if cell.fee_bp == 10 and cell.amplitude_pct == 100:
                    assert cell.stress_end_delta_rub == d.stress.series[-1].delta_rub
                    assert cell.stress_worst_delta_rub == d.stress.worst.delta_rub
                if cell.fee_bp == 0 and cell.amplitude_pct == 50:
                    assert cell.stress_end_delta_rub == pytest.approx(300)
            if storage == "postgres":
                store = ReportStore(os.environ["DECISION_TEST_PG_PASSWORD"])
            saved = call(
                lambda ch: report_rpc.ReportStoreStub(ch).GetReport(
                    report_pb.ReportKey(run_id=response.run_id), **report_auth
                ),
                store,
            )
            assert saved.report.SerializeToString(deterministic=True) == response.SerializeToString(
                deterministic=True
            )
            assert saved.base.result.snapshot_sha256 == saved.stress.result.snapshot_sha256
            if storage == 'postgres':
                run_id = str(uuid4())
                submission = scenario_pb.SubmitRunRequest(idempotency_key=run_id, selection=request_type(**selection))
                lookup = scenario_pb.SavedReportRequest(run_id=run_id, portfolio_sha256=selection['portfolio_sha256'])

                def submit_and_wait(ch):
                    runner = scenario_rpc.ScenarioRunnerStub(ch)
                    accepted = runner.SubmitRun(submission, **auth)
                    assert (accepted.run_id, accepted.state, accepted.lane) == (run_id, 'queued', 'ready')
                    end = monotonic() + 5
                    while monotonic() < end:
                        state = runner.GetRun(lookup, **auth)
                        if state.state in {'complete', 'partial', 'blocked', 'failed'}:
                            assert state.state in {'complete', 'partial'}, state
                            return
                        sleep(.05)
                    pytest.fail('async run did not finish')

                call(submit_and_wait, store, run_workers=True)
                recovered = call(lambda ch: scenario_rpc.ScenarioRunnerStub(ch).GetSavedReport(lookup, **auth), store)
                assert recovered.run_id == run_id and recovered.decision == d
                assert market.calls == 2
            market.dates[1] = "2026-01-08"
            with pytest.raises(grpc.RpcError) as err:
                call(
                    lambda ch: scenario_rpc.ScenarioRunnerStub(ch).RunScenario(
                        request_type(**selection), **auth
                    ),
                    store,
                )
            assert err.value.code() == grpc.StatusCode.INVALID_ARGUMENT
            with pytest.raises(grpc.RpcError) as err:
                call(
                    lambda ch: report_rpc.ReportStoreStub(ch).GetReport(
                        report_pb.ReportKey(run_id=request.context.run_id), **report_auth
                    ),
                    store,
                )
            assert err.value.code() == grpc.StatusCode.NOT_FOUND
            documents = tuple(
                json.loads(raw) for raw in (request.base.scenario_yaml, request.stress_scenario_yaml)
            )
            runs = (saved.base.result, saved.stress.result)
            days = {"asset_price_OIL": MARK, "asset_price_FUND": MARK}
            repeated = compare_decisions(request.rebalance, documents, runs, days, request.tickers)
            assert repeated.SerializeToString(deterministic=True) == d.SerializeToString(deterministic=True)
            request.rebalance.target_weight_bp = 0
            zero = compare_decisions(request.rebalance, documents, runs, days, request.tickers)
            assert zero.execution.reason == "zero_target"
            assert all(p.delta_rub == 0 for p in (*zero.base.series, *zero.stress.series))
            request.rebalance.target_weight_bp = 2000
            request.rebalance.buy_lot = 100
            skipped = compare_decisions(request.rebalance, documents, runs, days, request.tickers)
            assert skipped.execution.reason == "paired_lots_unavailable"
            assert skipped.execution.cash_rub == skipped.execution.fees_rub == 0
            assert all(p.initial_shares == p.shares for p in skipped.execution.positions)
    finally:
        engine.stop(0).wait()
