import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Barrier, Event, Thread
from unittest.mock import Mock

import grpc
import pytest

from gateway import (
    AgentRejected,
    DiscoveryClient,
    ScenarioClient,
    _demo_holdings,
    _history_keys,
    _refresh_query,
    handler_for,
)

pb, rpc = grpc.protos_and_services("scenario_agent/v1/scenario.proto")
TOKEN = "testGatewayToken" * 3
PORTFOLIO_BYTES = b'{"portfolio_snapshot_id":"portfolio-v1"}'
PORTFOLIO_SHA = hashlib.sha256(PORTFOLIO_BYTES).digest()
SELECTION = {"portfolioSnapshotId": "portfolio-v1", "scenarioId": "closure"}


class FakeAgent(rpc.ScenarioAgentServicer):
    status = None
    decision = None

    def __init__(self):
        self.calls = []

    def RunScenario(self, request, context):
        self.calls.append(
            (request.scenario_id, request.portfolio_snapshot_id, request.portfolio_sha256,
             dict(context.invocation_metadata()))
        )
        if self.status:
            context.abort(self.status, "private details")
        return pb.ScenarioReport(
            scenario_id=request.scenario_id,
            run_id="048ba994-b45e-4454-a379-d33e2991d6e5",
            title="Тестовый сценарий",
            series=[pb.ComparisonPoint(date="2026-02-24", base_rub=100, stress_rub=100)],
            contribution_date="2026-02-24",
            coverage=pb.Coverage(comparison_dates=1),
            decision=self.decision,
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
    portfolio = tmp_path / "portfolio.json"
    portfolio.write_bytes(PORTFOLIO_BYTES)
    agent = FakeAgent()
    with ThreadPoolExecutor(max_workers=1) as pool:
        grpc_server = grpc.server(pool)
        rpc.add_ScenarioAgentServicer_to_server(agent, grpc_server)
        port = grpc_server.add_insecure_port("127.0.0.1:0")
        grpc_server.start()
        try:
            with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
                handler = handler_for(ScenarioClient(channel, TOKEN), catalog, portfolio_path=portfolio)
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
    assert report["runId"] == "048ba994-b45e-4454-a379-d33e2991d6e5"
    assert report["end"]["baseRub"] == 100
    assert report["end"]["deltaPct"] is None and report["worst"] is None
    assert "decision" not in report
    [(scenario, portfolio, digest, metadata)] = agent.calls
    assert digest == PORTFOLIO_SHA
    assert (scenario, portfolio) == ("closure", "portfolio-v1")
    assert metadata["authorization"] == f"Bearer {TOKEN}"


def test_decision_is_optional_and_serializes_zero_fields(stack):
    port, agent = stack
    agent.decision = pb.DecisionComparison(
        execution=pb.DecisionExecution(status="skipped", reason="zero_target"),
        sensitivity=[pb.SensitivityPoint(execution_status="skipped")],
    )
    status, report = request(port, "/api/v1/runs", SELECTION)
    assert status == 200
    decision = report["decision"]
    assert decision["execution"]["cashRub"] == 0
    assert decision["sensitivity"][0]["amplitudePct"] == 0
    assert decision["sensitivity"][0]["executionStatus"] == "skipped"


@pytest.mark.parametrize(
    ("change", "status"), [({"modules": ["oil"]}, 400), ({"scenarioId": "unknown"}, 422)]
)
def test_invalid_selection_does_not_reach_agent(stack, change, status):
    port, agent = stack
    assert request(port, "/api/v1/runs", SELECTION | change)[0] == status
    assert not agent.calls


def test_public_holdings_returns_only_explicitly_synthetic_positions(tmp_path):
    path = tmp_path / "portfolio.json"
    doc = {"synthetic_holdings": True, "as_of": "2026-11-28T00:00:00Z", "valuation_currency": "RUB",
           "total_positions_value": "450000", "positions": [
               {"ticker": "LKOH", "instrument_type": "share", "instrument_uid": "not-exported",
                "quantity": "76", "position_value_in_valuation_currency": "450000"}]}
    path.write_text(json.dumps(doc))
    discovery = Mock()
    with ThreadingHTTPServer(("127.0.0.1", 0), handler_for(None, None, discovery, portfolio_path=path)) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            assert request(server.server_port, "/api/v1/portfolio") == (200, {
                "asOf": "2026-11-28", "totalRub": 450000,
                "positions": [{"ticker": "LKOH", "valueRub": 450000, "type": "share"}]})
            doc["synthetic_holdings"] = False
            path.write_text(json.dumps(doc))
            assert request(server.server_port, "/api/v1/portfolio") == (404, {"code": "portfolio_not_available"})
        finally:
            server.shutdown()
            worker.join()
    discovery.catalog.assert_not_called()


def test_demo_history_rejects_duplicate_and_future_valuations():
    point = {"date": "2026-11-27", "valueRub": 100}
    snapshot = {"synthetic_holdings": True, "as_of": "2026-11-28T00:00:00Z", "valuation_currency": "RUB",
                "total_positions_value": "100", "positions": [{"ticker": "LKOH", "instrument_type": "share",
                 "position_value_in_valuation_currency": "100"}]}
    assert _demo_holdings(json.dumps(snapshot | {"demo_value_history": [point]}))["history"] == [point]
    for history in ([point, point], [{**point, "date": "2026-11-29"}]):
        with pytest.raises(ValueError):
            _demo_holdings(json.dumps(snapshot | {"demo_value_history": history}))


def test_discovery_uses_ranked_hypotheses_without_demo_fallback(tmp_path):
    raw = json.dumps({"portfolio_snapshot_id": "portfolio-v1", "as_of": "2026-11-28T00:00:00Z",
                      "positions": [{"ticker": "TATN", "position_value_in_valuation_currency": "300000"},
                                    {"ticker": "LKOH", "position_value_in_valuation_currency": "450000"}]}).encode()
    snapshot = tmp_path / "portfolio.json"
    snapshot.write_bytes(raw)
    with grpc.insecure_channel("127.0.0.1:0") as channel:
        scenario = Mock(receipt_key=b"key")
        client = DiscoveryClient(channel, TOKEN, snapshot, scenario)
        client.stub = Mock()
        result = client.pb.RecommendResponse(portfolio_snapshot_id="portfolio-v1")
        result.recommendations.add(id="news-1", title="News title", kind=client.pb.Recommendation.PORTFOLIO,
                                   description="Precise hypothesis", source_ids=["news:1"], assumptions=["If A"])
        client.stub.Recommend.return_value = result
        catalog = client.catalog()
        card, = catalog["candidates"]
        digest = hashlib.sha256(raw).digest()
        chosen = json.loads(client.selected_recommendation("portfolio-v1", digest, card["id"]))
        assert chosen["description"] == "Precise hypothesis" and chosen["source_ids"] == ["news:1"]
        with pytest.raises(AgentRejected):
            client.selected_recommendation("portfolio-v1", b"wrong", card["id"])
        result.recommendations[0].id = "different-id"
        result.recommendations[0].title = "Paraphrased event"
        result.recommendations[0].source_ids.append("news:2")
        result.recommendations.add(id="new-event", title="Distinct event", kind=client.pb.Recommendation.PORTFOLIO,
                                   description="Independent evidence", source_ids=["news:3"])
        filtered = client.catalog("portfolio-v1", card["historyKeys"])
        assert [c["title"] for c in filtered["candidates"]] == ["Distinct event"]
        assert not filtered["recommendationsUnavailable"]
        assert len(client.catalog("other-portfolio", card["historyKeys"])["candidates"]) == 2
        client.stub.Recommend.return_value = client.pb.RecommendResponse(portfolio_snapshot_id="portfolio-v1")
        empty = client.catalog()
        assert empty["candidates"] == [] and not empty["recommendationsUnavailable"]
        for wrong_id in ("", "other-portfolio"):
            client.stub.Recommend.return_value = client.pb.RecommendResponse(portfolio_snapshot_id=wrong_id)
            unavailable = client.catalog()
            assert unavailable["candidates"] == [] and unavailable["recommendationsUnavailable"]
        client.stub.Recommend.side_effect = ValueError("unavailable")
        outage = client.catalog()
        assert not outage["candidates"] and outage["recommendationsUnavailable"]
    scenario.supported.assert_not_called()
    assert client.stub.Recommend.call_args.args[0].portfolio_json == raw
    assert card["available"] and card["planningRequired"] and catalog["customScenarioSupported"]


def test_recommendation_is_scoped_to_issuer_portfolio_and_lifetime(tmp_path, monkeypatch):
    now = 100.0
    monkeypatch.setattr("gateway.monotonic", lambda: now)
    ownership = ("portfolio-v1", b"p" * 32)
    payload = b'{"description":"Exact selected scenario"}'
    ident = "rec-" + hashlib.sha256(ownership[1] + payload).hexdigest()
    snapshot = tmp_path / "portfolio.json"
    with grpc.insecure_channel("127.0.0.1:0") as channel:
        client = DiscoveryClient(channel, TOKEN, snapshot)
        client._issue(ownership, payload, ident)
        now += 3599
        assert client.selected_recommendation(*ownership, ident) == payload
        for other in (("other", ownership[1]), (ownership[0], b"q" * 32)):
            with pytest.raises(AgentRejected):
                client.selected_recommendation(*other, ident)
        now += 1
        with pytest.raises(AgentRejected):
            client.selected_recommendation(*ownership, ident)
        client._issue(ownership, payload, ident)
        restarted = DiscoveryClient(channel, TOKEN, snapshot)
        with pytest.raises(AgentRejected):
            restarted.selected_recommendation(*ownership, ident)
        for i in range(1024):
            client._issue(ownership, payload, f"new-{i}")
        with pytest.raises(AgentRejected):
            client.selected_recommendation(*ownership, ident)
        assert client.selected_recommendation(*ownership, "new-1023") == payload


def test_concurrent_catalog_requests_share_discovery_but_not_exclusions(tmp_path, monkeypatch):
    snapshot = tmp_path / 'portfolio.json'
    portfolio_id = 'portfolio-v1'
    snapshot.write_text(json.dumps({'portfolio_snapshot_id': portfolio_id, 'positions': [], 'as_of': '2026-11-28'}))
    started, joined, release = Event(), Event(), Event()
    from concurrent.futures import Future

    class ObservedFuture(Future):
        def result(self, *args, **kwargs):
            joined.set()
            return super().result(*args, **kwargs)

    monkeypatch.setattr('gateway.Future', ObservedFuture)
    with grpc.insecure_channel('127.0.0.1:0') as channel, ThreadPoolExecutor(2) as pool:
        client = DiscoveryClient(channel, TOKEN, snapshot)
        response = client.pb.RecommendResponse(portfolio_snapshot_id=portfolio_id)
        response.recommendations.add(id='test', title='Test', description='A hypothesis',
                                     kind=client.pb.Recommendation.PORTFOLIO, source_ids=['news:1'])

        def recommend(*args, **kwargs):
            started.set()
            assert release.wait(5)
            return response

        client.stub = Mock()
        client.stub.Recommend.side_effect = recommend
        first = pool.submit(client.catalog)
        try:
            assert started.wait(5)
            keys = _history_keys({'id': 'test', 'title': 'Test', 'source_ids': ['news:1']})
            second = pool.submit(client.catalog, response.portfolio_snapshot_id, keys)
            assert joined.wait(5)
        finally:
            release.set()
        assert len(first.result()['candidates']) == 1
        assert second.result()['candidates'] == []
        assert client.stub.Recommend.call_count == 1
        client.catalog()
        assert client.stub.Recommend.call_count == 2


def test_concurrent_discovery_does_not_share_responses_across_snapshot_digests(tmp_path):
    portfolio_id = "same-id"
    snapshots = [json.dumps({"portfolio_snapshot_id": portfolio_id, "revision": n}).encode() for n in (1, 2)]
    overlap = Barrier(2, timeout=5)
    with grpc.insecure_channel("127.0.0.1:0") as channel, ThreadPoolExecutor(2) as pool:
        client = DiscoveryClient(channel, TOKEN, tmp_path / "portfolio.json")

        def recommend(request, **_):
            overlap.wait()
            response = client.pb.RecommendResponse(portfolio_snapshot_id=portfolio_id)
            response.recommendations.add(id=str(json.loads(request.portfolio_json)["revision"]))
            return response

        client.stub = Mock()
        client.stub.Recommend.side_effect = recommend
        futures = [pool.submit(client._recommend, raw, hashlib.sha256(raw).digest(), portfolio_id)
                   for raw in snapshots]
        assert [f.result(timeout=6).recommendations[0].id for f in futures] == ["1", "2"]
        assert client.stub.Recommend.call_count == 2


def test_refresh_validates_keys_and_normalizes_titles():
    first = _history_keys({"id": "first", "title": "Цены на нефть — вверх!"})
    second = _history_keys({"id": "other", "title": "цены на нефть вверх"})
    assert first[0] != second[0] and first[1] == second[1]
    assert _refresh_query(f"forPortfolio=p1&exclude={first[0]}&exclude={first[1]}") == ("p1", set(first))
    for query in ("exclude=x", "forPortfolio=p1&exclude=x", "forPortfolio=p1&forPortfolio=p2&exclude=x"):
        with pytest.raises(ValueError):
            _refresh_query(query)


def test_discovery_post_defers_to_scenario_agent_without_regenerating_catalog(tmp_path):
    portfolio = tmp_path / "portfolio.json"
    portfolio.write_bytes(PORTFOLIO_BYTES)
    agent = Mock()
    agent.run.return_value = {"scenarioId": "closure"}
    discovery = Mock()
    recommendation = b'{"description":"Exact selected scenario"}'
    discovery.selected_recommendation.return_value = recommendation
    with ThreadingHTTPServer(("127.0.0.1", 0), handler_for(agent, None, discovery, portfolio_path=portfolio)) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            assert request(server.server_port, "/api/v1/runs", SELECTION) == (200, {"scenarioId": "closure"})
            agent.run.assert_called_once_with("closure", "portfolio-v1", PORTFOLIO_SHA, recommendation=recommendation)
            discovery.selected_recommendation.assert_called_once_with("portfolio-v1", PORTFOLIO_SHA, "closure")
            agent.reset_mock()
            description = "Предложение нефти: −7,25%"
            custom = {"portfolioSnapshotId": "portfolio-v1", "description": description}
            assert request(server.server_port, "/api/v1/runs", custom | SELECTION)[0] == 400
            assert request(server.server_port, "/api/v1/runs", custom | {"description": "\ud800"})[0] == 400
            agent.run.assert_not_called()
            agent.run.return_value = {"scenarioId": "custom-test"}
            assert request(server.server_port, "/api/v1/runs", custom) == (200, {"scenarioId": "custom-test"})
            agent.run.assert_called_once_with("", "portfolio-v1", PORTFOLIO_SHA, description=description)
        finally:
            server.shutdown()
            worker.join()
    discovery.catalog.assert_not_called()


def test_unavailable_agent_does_not_fall_back(stack):
    port, agent = stack
    agent.status = grpc.StatusCode.UNAVAILABLE
    assert request(port, "/api/v1/runs", SELECTION) == (503, {"code": "scenario_agent_unavailable"})
