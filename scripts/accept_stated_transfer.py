"""Accept scenario 15 or selected normalized scenarios via HTTP, gRPC and PostgreSQL.

Run against a disposable libpq database (PGHOST/PGPORT/PGDATABASE/PGUSER).
No Discovery, LLM or market dependencies are needed for the stated outcome.
"""

import argparse
import hashlib
import json
import os
import time
from contextlib import ExitStack, contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from uuid import UUID, uuid4

import grpc
from gateway import ScenarioClient, handler_for
from probe_geopolitical_scenarios import (
    COHORTS,
    SCENARIOS,
    check_saved,
    parse_scenarios,
    request_json,
)
from scenario_workflow import ScenarioAgent
from scenario_workflow import create_server as create_planner
from t_simulation_service.report_store import ReportStore
from t_simulation_service.server import create_server as create_simulation


@contextmanager
def stack(portfolio, manifest, store, tokens):
    agent, simulation, planner_token, gateway = tokens
    workers = []
    with ExitStack() as cleanup:
        def serve(server):
            port = server.add_insecure_port("127.0.0.1:0")
            server.start()
            cleanup.callback(lambda: server.stop(0).wait())
            return cleanup.enter_context(grpc.insecure_channel(f"127.0.0.1:{port}"))

        market = None
        if os.getenv("MARKET_REFERENCE_ARCHIVE"):
            import market_rpc

            market = market_rpc.rpc.MarketDataStub(serve(market_rpc.create_server("D" * 32, "M" * 32)))
        planner = serve(create_planner(ScenarioAgent(None, portfolio, manifest, agent, simulation,
                                                     market=market, probe_token="M" * 32, plan_token=planner_token)))
        reports = grpc.services("result_delivery/v1/report.proto")
        runner = serve(create_simulation(None, None, simulation, "R" * 32, "E" * 32, store=store,
            planner=reports.ScenarioPlannerStub(planner), plan_token=planner_token, gateway_token=gateway,
            workers=workers))

        def stop_workers():
            for worker in workers:
                worker.stop.set()
                for thread in worker.threads:
                    thread.join(timeout=6)

        cleanup.callback(stop_workers)
        client = ScenarioClient(planner, agent, runner_channel=runner, runner_token=gateway)
        # Discovery enables the free-text HTTP path; no Discovery methods may be called for this run.
        http = cleanup.enter_context(ThreadingHTTPServer(("127.0.0.1", 0),
            handler_for(client, None, object(), portfolio_path=portfolio)))
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        cleanup.callback(http.shutdown)
        yield f"http://127.0.0.1:{http.server_port}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portfolio", required=True, type=Path)
    parser.add_argument("--scenario", type=int, choices=range(1, 16), default=15)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not os.environ.get("PGHOST", "").startswith("/") or os.getenv("PGDATABASE") != "scenario_acceptance":
        parser.error("requires a disposable local Unix-socket database named scenario_acceptance")
    submission = dict(parse_scenarios(SCENARIOS.read_text(encoding="utf-8")))[args.scenario]
    portfolio = args.portfolio.resolve()
    portfolio_id = json.loads(portfolio.read_bytes())["portfolio_snapshot_id"]
    tokens = tuple(uuid4().hex for _ in range(4))
    store = ReportStore("")
    store.initialize()
    with TemporaryDirectory() as workdir:
        manifest = Path(workdir) / "manifest.json"
        manifest.write_text('{"schema_version":1,"scenarios":[]}', encoding="utf-8")
        with stack(portfolio, manifest, store, tokens) as url:
            status, reply = request_json(url + "/api/v1/runs", data={"portfolioSnapshotId": portfolio_id,
                "description": submission}, headers={"Content-Type": "application/json", "Idempotency-Key": str(uuid4())})
            assert status == 202, (status, reply)
            run_id, receipt = reply["runId"], reply["reportReceipt"]
            headers = {"X-Report-Receipt": receipt}
            deadline = time.monotonic() + 30
            while True:
                status, state = request_json(url + "/api/v1/runs/" + run_id, headers=headers)
                assert status == 200 and state["runId"] == run_id, (status, state)
                if state["state"] not in ("queued", "preparing", "planning", "running", "executing"):
                    break
                assert time.monotonic() < deadline, state
                time.sleep(0.25)
            assert state["state"] == "partial", state
            status, original = request_json(url + "/api/v1/reports/" + run_id, headers=headers)
            assert status == 200, (status, original)
            before = store.get(UUID(run_id))
            assert before, run_id
        with stack(portfolio, manifest, store, tokens) as url:
            status, saved = request_json(url + "/api/v1/reports/" + run_id, headers=headers)
            assert status == 200 and saved == original, (status, saved)
            status, state_after = request_json(url + "/api/v1/runs/" + run_id, headers=headers)
            assert status == 200 and state_after == state
            wrong_receipt = ("1" if receipt[0] == "0" else "0") + receipt[1:]
            for invalid in (None, {"X-Report-Receipt": wrong_receipt}):
                try:
                    request_json(url + "/api/v1/reports/" + run_id, headers=invalid)
                except HTTPError as exc:
                    if exc.code != 404:
                        raise
                    exc.close()
                else:
                    raise AssertionError("report must not be readable without a matching receipt")
    assert ReportStore("").get(UUID(run_id)) == before, run_id
    saved_proto = grpc.protos("result_delivery/v1/report.proto").RunReport.FromString(before)
    assert saved_proto.context.selection_reason == saved_proto.report.passport.selection_reason == submission
    assert saved_proto.context.run_id == saved_proto.report.run_id == run_id
    assert saved["runId"] == run_id
    assert saved["passport"]["selectionReason"] == submission
    if args.scenario in COHORTS:
        verified = check_saved(saved, run_id, args.scenario, submission)
        assert verified["inputBasis"] == "agent_illustrative"
        assert saved_proto.non_portfolio_plan.WhichOneof("requested_outcome") == "cohort_sensitivity"
    elif args.scenario == 11:
        gas = saved["gasCapacity"]
        assert gas["volumeBcm"] == [2.54, 3.0]
        assert all(row["availabilityEvidenceUrl"].startswith("https://web.archive.org/")
                   for row in gas["reference"]["editions"])
    elif args.scenario in (9, 10, 12, 14):
        quantity = saved["scopedQuantity"]
        channel, grid = {9: ("OPEC_PLUS_QUOTA_REDUCTION", (1, 3, 5)),
                         10: ("BOSPORUS_OIL_TANKER_FLOW", (5, 15, 30)),
                         12: ("EU_RUSSIAN_LNG_CONTRACT_ELIGIBILITY", (25, 50, 75)),
                         14: ("PANAMA_CONTRACT_RETURN_ELIGIBILITY", (25, 50, 75))}[args.scenario]
        assert quantity["channel"] == channel
        if args.scenario == 9:
            assert quantity["relativeStart"] == "one_month_after_relief" and "months" not in quantity
        elif args.scenario == 12:
            assert quantity["relativeEnd"] == "end_of_next_winter" and "months" not in quantity
        else:
            assert quantity["months"] == 3
        assert quantity["parameterBasis"] == "agent_illustrative"
        assert quantity["points"] == [{"restrictedPct": p, "notRestrictedByThisMeasurePct": 100 - p} for p in grid]
        assert saved_proto.non_portfolio_plan.WhichOneof("requested_outcome") == "scoped_quantity"
    elif args.scenario == 5:
        cost = saved["fixedBaseCost"]
        assert cost["parameterBasis"] == "agent_illustrative" and cost["exposureUnits"] == 1_000_000
        assert [p["savingsUnits"] for p in cost["points"]] == [500, 1000, 2500]
        assert saved_proto.non_portfolio_plan.fixed_base_cost.grid_version == "gulf_premium_grid_v1"
    elif args.scenario == 6:
        sweep = saved["tankerSensitivity"]
        assert sweep["parameterBasis"] == "agent_illustrative" and sweep["months"] == 1
        assert [p["lostBpsOfBaseline"] for p in sweep["points"]] == [250, 625, 1250, 500, 1250, 2500, 750, 1875, 3750]
        assert "tankerFlow" not in saved and not saved["passport"]["modules"]
    else:
        assert saved["statedTransfers"] == {"windowDays": 7, "completedTransfers": 0}
    assert saved["positions"] == saved["series"] == []
    assert not {"currency", "end", "startDate", "endDate", "decision"} & saved.keys()
    saved.pop("reportReceipt", None)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump({"scenarioNumber": args.scenario, "environment": "local_isolated_postgresql_http",
                   "readAfterServiceRestart": True, "storedProtoSha256": hashlib.sha256(before).hexdigest(),
                   "state": state["state"], "report": saved},
                  file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(run_id, args.output)


if __name__ == "__main__":
    main()
