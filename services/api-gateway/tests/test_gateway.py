import json
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread

import grpc
import pytest

from gateway import ScenarioClient, handler_for

pb, rpc = grpc.protos_and_services("scenario_agent/v1/scenario.proto")
TOKEN = "testGatewayToken" * 3
SELECTION = {"portfolioSnapshotId": "portfolio-v1", "scenarioId": "closure"}


class FakeAgent(rpc.ScenarioAgentServicer):
    status = None

    def __init__(self):
        self.calls = []

    def RunScenario(self, request, context):
        self.calls.append(
            (request.scenario_id, request.portfolio_snapshot_id, dict(context.invocation_metadata()))
        )
        if self.status:
            context.abort(self.status, "private details")
        return pb.ScenarioReport(
            scenario_id=request.scenario_id,
            title="Тестовый сценарий",
            series=[pb.ComparisonPoint(date="2026-02-24", base_rub=100, stress_rub=100)],
            contribution_date="2026-02-24",
            coverage=pb.Coverage(comparison_dates=1),
        )


@pytest.fixture
def stack(tmp_path):
    catalog = tmp_path / "scenarios.json"
    catalog.write_text(
        json.dumps(
            {
                "portfolioSnapshotId": "portfolio-v1",
                "portfolioLabel": "Portfolio",
                "positionCount": 1,
                "valuationDate": "2026-02-24",
                "candidates": [
                    {
                        "id": "closure",
                        "title": "Closure",
                        "reason": "Stress",
                        "endDate": "2026-02-24",
                        "available": True,
                        "private_module_refs": ["not for browser"],
                    }
                ],
            }
        )
    )
    agent = FakeAgent()
    with ThreadPoolExecutor(max_workers=1) as pool:
        grpc_server = grpc.server(pool)
        rpc.add_ScenarioAgentServicer_to_server(agent, grpc_server)
        port = grpc_server.add_insecure_port("127.0.0.1:0")
        grpc_server.start()
        try:
            with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
                handler = handler_for(ScenarioClient(channel, TOKEN), catalog)
                with ThreadingHTTPServer(("127.0.0.1", 0), handler) as gateway:
                    thread = Thread(target=gateway.serve_forever, kwargs={"poll_interval": 0.01})
                    thread.start()
                    try:
                        yield gateway.server_address[1], agent
                    finally:
                        gateway.shutdown()
                        thread.join()
        finally:
            grpc_server.stop(grace=None).wait()


def request(port, path, body=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        if body is None:
            connection.request("GET", path)
        else:
            connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.load(response)
    finally:
        connection.close()


def test_gateway_catalog_and_report(stack):
    port, agent = stack
    status, catalog = request(port, "/api/v1/scenarios")
    assert status == 200
    assert "private_module_refs" not in catalog["candidates"][0]
    status, report = request(port, "/api/v1/runs", SELECTION)
    assert status == 200
    assert report["end"]["baseRub"] == 100
    assert report["end"]["deltaPct"] is None and report["worst"] is None
    [(scenario, portfolio, metadata)] = agent.calls
    assert (scenario, portfolio) == ("closure", "portfolio-v1")
    assert metadata["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    ("change", "status"), [({"modules": ["oil"]}, 400), ({"scenarioId": "unknown"}, 422)]
)
def test_invalid_selection_does_not_reach_agent(stack, change, status):
    port, agent = stack
    assert request(port, "/api/v1/runs", SELECTION | change)[0] == status
    assert not agent.calls


def test_unavailable_agent_does_not_fall_back(stack):
    port, agent = stack
    agent.status = grpc.StatusCode.UNAVAILABLE
    assert request(port, "/api/v1/runs", SELECTION) == (503, {"code": "scenario_agent_unavailable"})
