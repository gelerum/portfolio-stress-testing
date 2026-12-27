"""Credential-free HTTP → queue → planner → Engine → persisted report check in Compose."""

import json
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread
from time import monotonic, sleep
from unittest.mock import Mock
from uuid import UUID, uuid4

import grpc
import pytest
from gateway import DiscoveryClient, ScenarioClient, handler_for
from scenario_workflow import ScenarioAgent
from scenario_workflow import create_server as create_planner
from simulation_engine.server import create_server as create_engine
from t_simulation_service.report_store import ReportStore
from t_simulation_service.server import create_server as create_simulation
from t_simulation_service.server import engine_rpc, market_pb, registry_pb, report_rpc


def encoded(value):
    return json.dumps(value, ensure_ascii=False).encode()


def test_release_workflow(tmp_path):
    portfolio, manifest = (tmp_path / name for name in ('portfolio.json', 'manifest.json'))
    portfolio.write_bytes(encoded({'portfolio_snapshot_id': 'smoke', 'synthetic_holdings': True,
        'valuation_currency': 'RUB', 'as_of': '2026-01-09T23:59:59Z', 'total_positions_value': '150',
        'positions': [{'ticker': t, 'instrument_uid': 'demo-' + t, 'instrument_type': 'share',
                       'quantity_unit': 'security', 'quantity': '1', 'position_value_in_valuation_currency': v}
                      for t, v in [('T', '100'), ('U', '50')]]}))
    modules = {}
    entries = []
    for ident, partial in [('vetted', False), ('custom-template', True)]:
        drivers = {'quantity_T': (1, '1'), 'quantity_U': (0 if partial else 1, '1'),
                   'mark_T': (100, 'RUB'), 'mark_U': (0 if partial else 50, 'RUB'), 'supply_ratio': (1, '1')}
        def current(name):
            return {'op': 'current', 'name': name}
        outputs = {'position_value_T': {'op': 'multiply', 'args': [current('mark_T'), current('supply_ratio')]},
                   'position_value_U': current('mark_U'),
                   'portfolio_rub': {'op': 'add', 'args': [current('position_value_T'), current('position_value_U')]}}
        module = ident.replace('-', '_')
        raw = encoded({'schema_version': '1', 'id': module, 'version': 1, 'definition': {'outputs': outputs}})
        modules[module] = raw
        entries.append({'scenario_id': ident, 'kind': 'portfolio', 'title': ident, 'description': 'Smoke fixture',
            'source': 'fixture', 'source_ids': ['fixture:smoke'], 'portfolio_snapshot_id': 'smoke',
            'portfolio_sha256': sha256(portfolio.read_bytes()).hexdigest(), 'history_start': '2026-01-09',
            'bindings': {}, 'stress_drivers': {'supply_ratio': {'default': .95}},
            **({'custom_oil_supply': True, 'unpriced_equities': ['U']} if partial else {}),
            'modules': [{'id': module, 'version': 1, 'sha256': sha256(raw).hexdigest()}],
            'base': {'schema_version': '1', 'timeline': {'start': '2026-01-10', 'end': '2026-01-10'},
                     'fields': {k: {'kind': 'number', 'unit': unit} for k, (_, unit) in
                                (drivers | {key: (0, 'RUB') for key in outputs}).items()},
                     'drivers': {k: {'default': v} for k, (v, _) in drivers.items()}}})
    manifest.write_bytes(encoded({'schema_version': 1, 'scenarios': entries}))

    registry, market = Mock(), Mock()
    def resolve(req, **_):
        raw = modules[req.ref.id]
        assert req.ref.version == 1 and req.ref.sha256 == sha256(raw).digest()
        return registry_pb.ModuleVersion(ref=req.ref, yaml=raw, status=registry_pb.DEVELOPER_APPROVED)
    registry.Resolve.side_effect = resolve
    market.PrepareSnapshot.return_value = market_pb.SnapshotResult(snapshot_json=encoded({
        'schema_version': '1', 'version': 'smoke', 'cutoff': '2026-01-09T23:59:59Z', 'series': {}}))

    @contextmanager
    def stack():
        with ExitStack() as cleanup:
            def serve(server):
                port = server.add_insecure_port('127.0.0.1:0')
                server.start()
                cleanup.callback(lambda: server.stop(0).wait())
                return cleanup.enter_context(grpc.insecure_channel(f'127.0.0.1:{port}'))
            store = ReportStore('smoke-local-only')
            store.initialize()
            engine = serve(create_engine('E' * 32))
            planner = serve(create_planner(ScenarioAgent(None, portfolio, manifest, 'A' * 32, 'S' * 32,
                market=market, probe_token='M' * 32, plan_token='P' * 32)))
            workers = []
            sim = serve(create_simulation(registry, engine_rpc.SimulationEngineStub(engine), 'S' * 32,
                'R' * 32, 'E' * 32, store, market=market, market_token='M' * 32,
                planner=report_rpc.ScenarioPlannerStub(planner), plan_token='P' * 32,
                gateway_token='G' * 32, workers=workers))
            def stop_workers():
                for worker in workers:
                    worker.stop.set()
                    for thread in worker.threads:
                        thread.join(5)
            cleanup.callback(stop_workers)
            scenario = ScenarioClient(planner, 'A' * 32, runner_channel=sim, runner_token='G' * 32)
            discovery = DiscoveryClient(planner, 'D' * 32, portfolio, scenario)
            discovery.stub = Mock()
            recommendations = discovery.pb.RecommendResponse(portfolio_snapshot_id='smoke')
            recommendations.recommendations.add(id='unsupported', title='Unknown factor',
                kind=discovery.pb.Recommendation.PORTFOLIO, description='No admitted model for this hypothesis.',
                source_ids=['fixture:unsupported'])
            discovery.stub.Recommend.return_value = recommendations
            http = cleanup.enter_context(ThreadingHTTPServer(('127.0.0.1', 0),
                handler_for(scenario, None, discovery, portfolio_path=portfolio)))
            thread = Thread(target=http.serve_forever, kwargs={'poll_interval': .01})
            thread.start()
            def stop_http():
                http.shutdown()
                thread.join()
            cleanup.callback(stop_http)

            def request(path, data=None, headers=None):
                conn = HTTPConnection('127.0.0.1', http.server_port, timeout=5)
                try:
                    conn.request('GET' if data is None else 'POST', '/api/v1/' + path,
                                 None if data is None else encoded(data), {'Content-Type': 'application/json', **(headers or {})})
                    result = conn.getresponse()
                    return result.status, json.load(result)
                finally:
                    conn.close()
            yield request, store

    with stack() as (request, store):
        status, catalog = request('scenarios/prepared')
        assert status == 200 and [c['limitedPortfolioCoverage'] for c in catalog['candidates']] == [False, True]
        status, initial = request('scenarios')
        assert status == 200 and initial['portfolioRevision'] == catalog['portfolioRevision']
        card, = (item for item in initial['candidates'] if item['id'] == 'vetted')

        # Reading the catalog does not trigger Discovery. Refresh it explicitly.
        status, refresh = request('scenarios/refreshes', {})
        assert status == 202, refresh
        deadline = monotonic() + 10
        while True:
            status, result = request('scenarios/refreshes/' + refresh['id'])
            assert status == 200, result
            if result['state'] != 'running':
                break
            assert monotonic() < deadline, result
            sleep(.05)
        assert result['state'] == 'completed', result
        status, fresh = request('scenarios')
        assert status == 200 and fresh['portfolioRevision'] == catalog['portfolioRevision']
        unsupported, = (item for item in fresh['candidates'] if item.get('sourceIds') == ['fixture:unsupported'])
        saved = []
        refused = []
        for selection, expected, modeled, delta in (
                ({'scenarioId': card['id'], 'preparedTicket': card['preparedTicket']}, 'complete', 2, -5),
                ({'description': 'Предложение нефти: −10%'}, 'partial', 1, -10),
                ({'scenarioId': unsupported['id']}, 'blocked', 0, None)):
            submission = {'portfolioSnapshotId': 'smoke', **selection}
            key = {'Idempotency-Key': str(uuid4())}
            status, accepted = request('runs', submission, key)
            assert status == 202, accepted
            run_id = accepted['runId']
            headers = {'X-Report-Receipt': accepted['reportReceipt']}
            end = monotonic() + 10
            while True:
                status, result = request('runs/' + run_id, headers=headers)
                assert status == 200, result
                if result['state'] in {'complete', 'partial', 'blocked', 'failed'}:
                    break
                assert monotonic() < end, result
                sleep(.05)
            assert result['state'] == expected, result
            path = 'reports/' + run_id
            status, report = request(path, headers=headers)
            payload = store.get(UUID(run_id))
            if expected == 'blocked':
                assert result['code'] == 'recommendation_plan_unavailable'
                assert status == 404 and payload is None
                refused.append((run_id, headers, result))
            else:
                assert status == 200 and report['coverage']['modeledPositions'] == modeled
                assert report['coverage']['totalPositions'] == 2 and report['end']['deltaRub'] == pytest.approx(delta)
                assert report['coverage'].get('endBaseValueShare') == (1 if expected == 'complete' else None)
                saved.append((path, headers, run_id, report, sha256(payload).digest(), result, submission, key))
    calls = (registry.Resolve.call_count, market.PrepareSnapshot.call_count)
    with stack() as (request, store):
        for path, headers, run_id, report, digest, outcome, submission, key in saved:
            assert request(path, headers=headers) == (200, report)
            assert sha256(store.get(UUID(run_id))).digest() == digest
            assert request('runs/' + run_id, headers=headers) == (200, outcome)
            assert request('runs', submission, key) == (202, outcome)
        for run_id, headers, outcome in refused:
            assert request('runs/' + run_id, headers=headers) == (200, outcome)
            assert request('reports/' + run_id, headers=headers)[0] == 404
            assert store.get(UUID(run_id)) is None
        portfolio.write_bytes(portfolio.read_bytes() + b'\n')  # Same snapshot ID, different exact bytes.
        stale_submission = saved[0][-2]
        assert request('runs', stale_submission, {'Idempotency-Key': str(uuid4())}) == (
            409, {'code': 'recommendation_expired'})
    assert calls == (registry.Resolve.call_count, market.PrepareSnapshot.call_count)
