import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from socket import create_connection
from threading import Barrier, Event, Thread
from time import monotonic, sleep
from unittest.mock import Mock

import grpc
import pytest

from gateway import (
    AgentRejected,
    DiscoveryClient,
    ScenarioClient,
    _add_run_guidance,
    _demo_holdings,
    _history_keys,
    _refresh_filters,
    handler_for,
)

pb, rpc = grpc.protos_and_services("scenario_agent/v1/scenario.proto")
TOKEN = "testGatewayToken" * 3
PORTFOLIO_BYTES = b'{"portfolio_snapshot_id":"portfolio-v1"}'
PORTFOLIO_SHA = hashlib.sha256(PORTFOLIO_BYTES).digest()
SELECTION = {"portfolioSnapshotId": "portfolio-v1", "scenarioId": "closure"}


class FakeAgent(rpc.ScenarioAgentServicer, rpc.ScenarioRunnerServicer):
    status = None
    decision = None
    saved_report = None

    def __init__(self):
        self.calls = []
        self.jobs = {}
        self.accepted = Event()
        self.release = Event()
        self.submit_calls = 0

    def SubmitRun(self, request, context):
        self.submit_calls += 1
        key = request.idempotency_key
        previous = self.jobs.setdefault(key, request.selection)
        if previous != request.selection:
            context.abort(grpc.StatusCode.ALREADY_EXISTS, '')
        self.accepted.set()
        assert self.release.wait(4)
        return pb.RunStatus(run_id=key, state='queued', lane='ready')

    def GetRun(self, request, context):
        selection = self.jobs.get(request.run_id)
        if selection is None or selection.portfolio_sha256 != request.portfolio_sha256:
            context.abort(grpc.StatusCode.NOT_FOUND, '')
        return pb.RunStatus(run_id=request.run_id, state='complete', lane='ready', attempt=1)

    def GetSavedReport(self, request, context):
        if self.saved_report is None or request.run_id != self.saved_report.run_id:
            context.abort(grpc.StatusCode.NOT_FOUND, '')
        return self.saved_report

    def RunScenario(self, request, context):
        self.last_end_date = request.end_date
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
            series=[pb.ComparisonPoint(date=request.end_date or '2026-02-27', base_rub=100, stress_rub=100)],
            contribution_date=request.end_date or '2026-02-27',
            coverage=pb.Coverage(comparison_dates=1),
            decision=self.decision,
        )


@pytest.fixture
def stack(tmp_path, request):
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
                        "endDate": "2026-02-27",
                        "selectableEndDates": ["2026-02-26", "2026-02-27"],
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
        rpc.add_ScenarioRunnerServicer_to_server(agent, grpc_server)
        port = grpc_server.add_insecure_port("127.0.0.1:0")
        grpc_server.start()
        try:
            with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
                runner = {"runner_channel": channel, "runner_token": 'R' * 32} if getattr(request, 'param', False) else {}
                handler = handler_for(ScenarioClient(channel, TOKEN, **runner), catalog, portfolio_path=portfolio)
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


def request(port, path, body=None, headers=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        if body is None:
            connection.request("GET", path, headers=headers or {})
        else:
            connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json", **(headers or {})})
        response = connection.getresponse()
        return response.status, json.load(response)
    finally:
        connection.close()


def test_gateway_catalog_and_report(stack):
    port, agent = stack
    status, catalog = request(port, "/api/v1/scenarios")
    assert status == 200
    assert "private_module_refs" not in catalog["candidates"][0]
    assert catalog['candidates'][0]['selectableEndDates'] == ['2026-02-26', '2026-02-27']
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


def test_run_forwards_selected_end_date(stack):
    port, agent = stack
    status, report = request(port, '/api/v1/runs', SELECTION | {'endDate': '2026-02-26'})
    assert status == 200 and report['endDate'] == agent.last_end_date == '2026-02-26'


@pytest.mark.parametrize('stack', [True], indirect=True)
def test_end_date_is_bound_to_the_run_key(stack):
    port, runner = stack
    runner.release.set()
    headers = {'Idempotency-Key': '048ba994-b45e-4454-a379-d33e2991d6e5'}
    selection = SELECTION | {'endDate': '2026-02-26'}
    status, body = request(port, '/api/v1/runs', selection, headers)
    assert status == 202 and runner.jobs[body['runId']].end_date == '2026-02-26'
    assert request(port, '/api/v1/runs', selection, headers)[0] == 202
    assert request(port, '/api/v1/runs', selection | {'endDate': '2026-02-27'}, headers)[0] == 409


@pytest.mark.parametrize('stack', [True], indirect=True)
def test_saved_tanker_total_must_reconcile(stack):
    port, runner = stack
    runner.release.set()
    status, accepted = request(port, '/api/v1/runs', SELECTION, {'Idempotency-Key': '048ba994-b45e-4454-a379-d33e2991d6e5'})
    assert status == 202
    run_id = accepted['runId']
    runner.saved_report = pb.ScenarioReport(run_id=run_id, scenario_id=f'custom-{run_id}',
        coverage=pb.Coverage(comparison_dates=31), passport=pb.ReportPassport(),
        tanker_flow=pb.TankerFlowResult(scope=pb.TankerFlowScope(start_date='2027-01-01', baseline_mbd=12,
            affected_share=.5, cancelled_share_of_affected=.25), lost_million_bbl=46.5,
            days=[pb.TankerFlowPoint(date=f'2027-01-{d:02d}', baseline_mbd=12, retained_mbd=10.5) for d in range(1, 32)]))
    path, headers = '/api/v1/reports/' + run_id, {'X-Report-Receipt': accepted['reportReceipt']}
    status, report = request(port, path, headers=headers)
    assert status == 200 and report['tankerFlow']['lostMillionBbl'] == 46.5
    runner.saved_report.tanker_flow.lost_million_bbl = 0
    assert request(port, path, headers=headers) == (503, {'code': 'report_unavailable'})
    runner.saved_report.tanker_flow.lost_million_bbl = 46.5
    runner.saved_report.tanker_flow.days[0].retained_mbd = float('nan')
    assert request(port, path, headers=headers) == (503, {'code': 'report_unavailable'})


@pytest.mark.parametrize('stack', [True], indirect=True)
def test_async_run_is_recoverable_after_http_disconnect(stack):
    port, runner = stack
    key = '048ba994-b45e-4454-a379-d33e2991d6e5'
    headers = {'Idempotency-Key': key}
    body = json.dumps(SELECTION).encode()
    try:
        with create_connection(('127.0.0.1', port), timeout=5) as conn:
            conn.sendall((f'POST /api/v1/runs HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n'
                          f'Content-Length: {len(body)}\r\nIdempotency-Key: {key}\r\n\r\n').encode() + body)
            assert runner.accepted.wait(3)
    finally:
        runner.release.set()
    status, accepted = request(port, '/api/v1/runs', SELECTION, headers)
    assert status == 202 and accepted['state'] == 'queued'
    assert runner.submit_calls == 2 and list(runner.jobs) == [accepted['runId']]
    path = '/api/v1/runs/' + accepted['runId']
    assert request(port, path)[0] == 404
    assert request(port, path, headers={'X-Report-Receipt': '0' * 64})[0] == 404
    status, terminal = request(port, path, headers={'X-Report-Receipt': accepted['reportReceipt']})
    assert status == 200 and terminal['state'] == 'complete' and not runner.calls
    assert request(port, '/api/v1/runs', {**SELECTION, 'scenarioId': 'not-vetted'}, headers)[0] == 422


@pytest.mark.parametrize(("state", "kind"), [("queued", "searching_data"), ("failed", "data_search_exhausted"),
                                              (None, "retry_data_later")])
def test_data_recovery_guidance_depends_on_actual_state(state, kind):
    body = {"code": "market_data_recovery_pending"}
    if state is not None:
        body["state"] = state
    result = _add_run_guidance(body)
    assert result["guidance"] == {"kind": kind}
    assert result["code"] == "market_data_recovery_pending"


def test_planning_guidance_only_accepts_allowlisted_tags():
    tagged = {"code": "planning_gap", "detail": "[missing_parameter] Не указан объём."}
    assert _add_run_guidance(tagged) == {"code": "planning_gap", "detail": "Не указан объём.",
                                        "guidance": {"kind": "missing_parameter"}}
    assert "guidance" not in _add_run_guidance({"code": "planning_gap", "detail": "Не указан объём."})
    assert "guidance" not in _add_run_guidance({"code": "planning_gap", "detail": "[other] Сообщение."})
    assert "guidance" not in _add_run_guidance({"code": "module_preparation_required"})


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
    ("change", "status"), [({"modules": ["oil"]}, 400), ({"scenarioId": "unknown"}, 422),
                            ({'endDate': '2026-02-30'}, 400), ({'endDate': '2026-2-24'}, 400),
                            ({'scenarioId': 'rec-abc', 'endDate': '2026-02-24'}, 422)]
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


def test_prepared_catalog_is_independent_of_discovery_and_scoped(tmp_path):
    snapshot = tmp_path / 'portfolio.json'
    raw = b'{"portfolio_snapshot_id":"portfolio-v1","as_of":"2026-11-28T00:00:00Z","positions":[]}'
    snapshot.write_bytes(raw)
    digest = hashlib.sha256(raw).digest()
    with grpc.insecure_channel('127.0.0.1:0') as channel:
        scenario = Mock(receipt_key=b'key')
        scenario.supported.return_value = {
            'closure': {'id': 'closure', 'available': True, 'title': 'Closure', 'reason': 'Fixture',
                        'endDate': '2026-11-29', 'limitedPortfolioCoverage': True},
            'blocked': {'id': 'blocked', 'available': False},
            'rec-pinned': {'id': 'rec-pinned', 'available': True},
            **{f'oil-{i}': {'id': f'oil-{i}', 'available': True, 'title': label, 'reason': 'Fixture',
                           'endDate': '2026-11-30', 'variantGroup': 'oil', 'variantLabel': label,
                           'groupTitle': 'Oil supply', 'groupDescription': 'Effect through Brent',
                           'assumptions': [label, 'Fixed horizon'], 'limitedPortfolioCoverage': i == 0}
               for i, label in enumerate(('−5%', '−10%', '+5%', '+10%'))},
        }
        client = DiscoveryClient(channel, TOKEN, snapshot, scenario)
        client.stub = Mock()
        with ThreadingHTTPServer(('127.0.0.1', 0), handler_for(scenario, None, client,
                                                             portfolio_path=snapshot)) as server:
            worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01})
            worker.start()
            try:
                status, catalog = request(server.server_port, '/api/v1/scenarios')
                assert status == 200 and catalog['mode'] == 'recommendations'
                assert request(server.server_port, '/api/v1/scenarios') == (200, catalog)
                assert request(server.server_port, '/api/v1/scenarios/prepared?exclude=x')[0] == 400
            finally:
                server.shutdown()
                worker.join()
        scenario.supported.assert_called_once_with('portfolio-v1', digest, prepared_only=True)
        client.stub.Recommend.assert_not_called()
        assert not catalog.get('recommendationsUnavailable')
        card, group = catalog['candidates']
        assert card['id'] == 'closure' and card['limitedPortfolioCoverage']
        assert (group['id'], group['title'], group['assumptions']) == ('group-oil', 'Oil supply', ['Fixed horizon'])
        assert group['limitedPortfolioCoverage'] and 'preparedTicket' not in group
        assert [row['variantLabel'] for row in group['variants']] == ['−5%', '−10%', '+5%', '+10%']
        restarted = DiscoveryClient(channel, TOKEN, snapshot, scenario)
        for variant in group['variants']:
            restarted.check_prepared_ticket('portfolio-v1', digest, variant['id'], variant['preparedTicket'])
            with pytest.raises(AgentRejected):
                restarted.check_prepared_ticket('portfolio-v1', digest, group['id'], variant['preparedTicket'])
        ticket = card['preparedTicket']
        restarted.check_prepared_ticket('portfolio-v1', digest, 'closure', ticket)
        for other_digest, ident in ((digest, 'rec-pinned'), (digest, 'blocked'), (b'z' * 32, 'closure')):
            with pytest.raises(AgentRejected):
                restarted.check_prepared_ticket('portfolio-v1', other_digest, ident, ticket)


def test_pinned_cards_are_prepended_but_not_stored_as_refresh_results(tmp_path):
    snapshot = tmp_path / 'portfolio.json'
    portfolio_id = 'demo-diversified-a7c0c2058a36372fed2d9366'
    snapshot.write_text(json.dumps({'portfolio_snapshot_id': portfolio_id, 'as_of': '2026-11-28',
                                    'positions': [], 'synthetic_holdings': True}))
    oil = 'demo-diversified-brent-cut-10-week'
    supported = {oil: {'id': oil, 'title': 'Oil fixture', 'reason': 'Fixture',
                       'endDate': '2026-11-30', 'available': True}}
    with grpc.insecure_channel('127.0.0.1:0') as channel:
        scenario = Mock(receipt_key=b'key')
        scenario.supported.return_value = supported
        discovery = DiscoveryClient(channel, TOKEN, snapshot, scenario, issued_db=tmp_path / 'issued.sqlite3')
        response = discovery.pb.RecommendResponse(portfolio_snapshot_id=portfolio_id)
        response.recommendations.add(id='new', title='New event', description='Fixture', source_ids=['new'],
                                     kind=discovery.pb.Recommendation.PORTFOLIO)
        discovery.stub = Mock()
        discovery.stub.Recommend.return_value = response
        pinned = discovery.current_catalog()['candidates']
        assert len(pinned) == 4 and all(card['pinned'] for card in pinned)
        assert [card['available'] for card in pinned] == [False, True, False, False]
        digest = hashlib.sha256(snapshot.read_bytes()).digest()
        discovery.check_prepared_ticket(portfolio_id, digest, oil, pinned[1]['preparedTicket'])
        assert all('preparedTicket' not in card for card in pinned if not card['available'])
        assert discovery.refresh_catalog()
        current = discovery.current_catalog()['candidates']
        assert current[:4] == pinned and current[4]['title'] == 'New event'
        assert all(not card.get('pinned') for card in discovery._current(*discovery._snapshot())['catalog']['candidates'])
        assert 'pinned' not in discovery.catalog(prepared_only=True)['candidates'][0]


@pytest.mark.parametrize('outcome', ['new', 'exhausted', 'outage', 'portfolio_changed'])
def test_refresh_replaces_only_a_nonempty_current_catalog(tmp_path, outcome):
    snapshot = tmp_path / 'portfolio.json'
    snapshot.write_text('{"portfolio_snapshot_id":"portfolio-v1","as_of":"2026-11-28","positions":[]}')
    path = '/api/v1/scenarios/refreshes'
    excluded = _history_keys({'id': 'old', 'title': 'Old event'})[0]
    filters = {'portfolioSnapshotId': 'portfolio-v1', 'exclude': [excluded]}
    entered, release = Event(), Event()
    with grpc.insecure_channel('127.0.0.1:0') as channel:
        store = tmp_path / 'issued.sqlite3'
        scenario = Mock(receipt_key=b'key')
        scenario.supported.return_value = {}
        discovery = DiscoveryClient(channel, TOKEN, snapshot, scenario, issued_db=store)
        discovery.stub = Mock()
        response = discovery.pb.RecommendResponse(portfolio_snapshot_id='portfolio-v1')
        events = [('old', 'Old event')] if outcome == 'exhausted' else [('old', 'Old event'), ('new', 'New event')]
        for ident, title in events:
            response.recommendations.add(id=ident, title=title, description='Fixture', source_ids=[ident],
                                         kind=discovery.pb.Recommendation.PORTFOLIO)

        def recommend(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError('Submission waited for Discovery')
            if outcome == 'outage':
                raise grpc.RpcError()
            return response

        discovery.stub.Recommend.side_effect = recommend
        with ThreadingHTTPServer(('127.0.0.1', 0), handler_for(None, None, discovery)) as server:
            worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01})
            worker.start()
            try:
                port = server.server_port
                assert request(port, path, {'portfolioSnapshotId': 'portfolio-v1', 'exclude': ['bad']})[0] == 400
                status, initial = request(port, '/api/v1/scenarios')
                assert status == 200
                assert [row['title'] for row in initial['candidates']] == ['Акции портфеля дешевеют на 10%']
                assert request(port, '/api/v1/scenarios?forPortfolio=portfolio-v1')[0] == 400
                discovery.stub.Recommend.assert_not_called()
                status, receipt = request(port, path, filters)
                assert status == 202 and entered.wait(1)
                job = f'{path}/{receipt["id"]}'
                assert request(port, job) == (200, {'state': 'running'})
                assert request(port, path, filters) == (202, receipt)
                assert request(port, path, {})[0] == 429
                assert request(port, path + '/' + '0' * 32)[0] == 404
                assert request(port, '/api/v1/scenarios') == (200, initial)
                original = snapshot.read_bytes()
                if outcome == 'portfolio_changed':
                    # Even reuse of the snapshot ID must not publish cards against new bytes.
                    snapshot.write_bytes(original + b'\n')
                release.set()
                end = monotonic() + 2
                while monotonic() < end:
                    status, result = request(port, job)
                    assert status == 200
                    if result['state'] != 'running':
                        break
                    sleep(0.01)
                expected = {'new': {'state': 'completed'}, 'exhausted': {'state': 'unchanged'},
                            'outage': {'state': 'failed', 'code': 'scenario_catalog_unavailable'},
                            'portfolio_changed': {'state': 'failed', 'code': 'unknown_portfolio'}}
                assert result == expected[outcome]
                assert request(port, job) == (200, result)
                if outcome == 'portfolio_changed':
                    snapshot.write_bytes(original)
                status, current = request(port, '/api/v1/scenarios')
                assert status == 200
                if outcome == 'new':
                    assert [row['title'] for row in current['candidates']] == ['New event']
                else:
                    assert current == initial
                discovery.stub.Recommend.assert_called_once()
                restarted = DiscoveryClient(channel, TOKEN, snapshot, scenario, issued_db=store)
                restarted.stub = Mock()
                assert restarted.current_catalog()['candidates'] == current['candidates']
                restarted.stub.Recommend.assert_not_called()
                card, = current['candidates']
                digest = hashlib.sha256(original).digest()
                assert card['available'] and card['planningRequired']
                payload = restarted.selected_recommendation('portfolio-v1', digest, card['id'])
                assert json.loads(payload)['title'] == card['title']
                if outcome == 'new':
                    restarted.stub.Recommend.return_value = response
                    assert not restarted.refresh_catalog()
                    assert restarted.current_catalog()['candidates'] == current['candidates']
            finally:
                release.set()
                server.shutdown()
                worker.join()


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


def test_persisted_recommendation_survives_restart_and_keeps_portfolio_scope(tmp_path):
    snapshot = tmp_path / 'portfolio.json'
    store = tmp_path / 'issued.sqlite3'
    ownership = ('portfolio-v1', b'p' * 32)
    payload = b'{"description":"Exact selected scenario"}'
    ident = 'rec-' + hashlib.sha256(ownership[1] + payload).hexdigest()
    with grpc.insecure_channel('127.0.0.1:0') as channel:
        DiscoveryClient(channel, TOKEN, snapshot, issued_db=store)._issue(ownership, payload, ident)
        restarted = DiscoveryClient(channel, TOKEN, snapshot, issued_db=store)
        assert restarted.selected_recommendation(*ownership, ident) == payload
        for other in (('other', ownership[1]), (ownership[0], b'q' * 32)):
            with pytest.raises(AgentRejected):
                restarted.selected_recommendation(*other, ident)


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
    assert _refresh_filters('p1', first) == ('p1', set(first))
    for portfolio_id, keys in (('', first), ('p1', ['x']), ('p1', first * 100)):
        with pytest.raises(ValueError):
            _refresh_filters(portfolio_id, keys)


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
