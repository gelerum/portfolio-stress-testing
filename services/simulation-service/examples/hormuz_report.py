"""Local block 04 example. Both trajectories come from SimulationService.Run."""

import argparse
import hashlib
import json
import os
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import grpc
from google.protobuf.json_format import MessageToDict

from base_coffee_demo import simulate_registered
from scenario_runner import LIBRARY, load_suite
from t_simulation_service.result_delivery import MAX_REPORT_BYTES, assemble_report, pb


def run():
    portfolio, snapshot = load_suite(Path("scenarios/hormuz-portfolio/v3/suite.json"))
    demand, _ = load_suite(Path("scenarios/hormuz-oil-demand/v2/suite.json"))
    closed = portfolio["specification"]
    closed["fields"].update(demand["specification"]["fields"])
    closed["drivers"].update(demand["specification"]["drivers"])
    open_strait = deepcopy(closed)
    open_strait["drivers"]["closure_active"] = {"default": False}
    refs = [{**item, "sha256": bytes.fromhex(item["sha256"])} for item in portfolio["dependencies"]]
    for name, version in (("oil_demand", 3), ("portfolio", 3)):
        raw = (LIBRARY / f"{name}.v{version}.yaml").read_bytes()
        refs.append({"id": name, "version": version, "sha256": hashlib.sha256(raw).digest()})
    base = pb.Branch(result=simulate_registered(open_strait, snapshot, refs), modules=refs)
    stress = pb.Branch(result=simulate_registered(closed, snapshot, refs), modules=refs)

    # Independent reference risk report for this specific synthetic snapshot, in RUB.
    dates = ["2026-02-26", "2026-02-27", "2026-02-28", "2026-03-01", "2026-03-02"]
    risk = pb.RiskInput(base_specification_sha256=base.result.specification_sha256,
                        stress_specification_sha256=stress.result.specification_sha256,
                        snapshot_sha256=base.result.snapshot_sha256,
                        worst_date=dates[-1], contribution_date=dates[-1],
                        coverage={"modeled_positions": 13, "total_positions": 13, "comparison_dates": 5},
                        limitations=["Оценка риска задана тестовой фикстурой блока 04."])
    for day, delta in zip(dates, [0, 460, 460, 460, -88], strict=True):
        risk.effects.add(date=day, delta_rub=delta, delta_pct=delta * 100 / 1060)
    for ticker in "GAZP LKOH MTSS NLMK NVTK SIBN SNGS T TATN TRNFP YDEX".split():
        risk.positions.add(ticker=ticker, delta_rub=-8)
    for ticker in ("SBMM", "SBER"):
        risk.positions.add(ticker=ticker, delta_rub=0)

    context = pb.ReportContext(run_id=str(uuid4()), scenario_id="hormuz-closure",
                               title="Перекрытие Ормузского пролива", portfolio_snapshot_id="hormuz-fixture-13",
                               source="synthetic:hormuz_market_v3", assumptions=[
                                   "13 фиксированных позиций по одной единице.",
                                   "В стрессовой ветке пролив закрыт с 27 февраля по 1 марта включительно.",
                               ])
    result = assemble_report(context, base, stress, risk)
    report = result.report
    assert [point.date for point in report.series] == dates
    assert [point.base_rub for point in report.series] == [1060] * 5
    assert [point.stress_rub for point in report.series] == [1060, 1520, 1520, 1520, 972]
    assert [row.values["brent_usd"].number for row in result.base.result.days] == [80] * 5
    assert [row.values["brent_usd"].number for row in result.stress.result.days] == [80, 100, 100, 100, 80]
    assert report.worst == report.series[-1] and report.worst.delta_rub == -88
    assert report.coverage == risk.coverage and list(report.positions) == list(risk.positions)
    base_final = base.result.days[-1].values
    stress_final = stress.result.days[-1].values
    for position in report.positions:
        key = "position_value_" + position.ticker
        assert key in base_final and key in stress_final
        assert stress_final[key].number - base_final[key].number == position.delta_rub
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--get", metavar="RUN_ID", help="read a saved report without rerunning the simulation")
    args = parser.parse_args()
    options = (("grpc.max_send_message_length", MAX_REPORT_BYTES), ("grpc.max_receive_message_length", MAX_REPORT_BYTES))
    auth = (("authorization", "Bearer " + os.environ["SIMULATION_AGENT_TOKEN"]),)
    with grpc.insecure_channel(os.getenv("SIMULATION_TARGET", "simulation-service:50052"), options=options) as channel:
        store = grpc.services("result_delivery/v1/report.proto").ReportStoreStub(channel)
        if args.get:
            result = store.GetReport(pb.ReportKey(run_id=args.get), metadata=auth, timeout=30)
        else:
            assembled = run()
            receipt = store.SaveReport(assembled, metadata=auth, timeout=30)
            result = store.GetReport(pb.ReportKey(run_id=receipt.run_id), metadata=auth, timeout=30)
            if result != assembled:
                raise ValueError("stored report differs from the assembled report")
    print(json.dumps(MessageToDict(result, always_print_fields_with_no_presence=True), ensure_ascii=False, indent=2))
