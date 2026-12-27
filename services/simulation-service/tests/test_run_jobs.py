"""Queue contract tests; set TEST_RUN_JOBS_DSN to an isolated PostgreSQL database."""

import json
import os
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import grpc
import psycopg
import pytest
from psycopg import sql

from t_simulation_service import job_summary, report_store, run_jobs
from t_simulation_service.server import report_pb, scenario_pb


@pytest.fixture
def jobs():
    dsn = os.getenv('TEST_RUN_JOBS_DSN')
    if not dsn:
        pytest.skip('requires isolated PostgreSQL via TEST_RUN_JOBS_DSN')
    schema = 'test_' + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
        try:
            class Store(report_store.ReportStore):
                def connect(self):
                    return psycopg.connect(dsn, options=f'-c search_path={schema}')

            store = Store(None)
            store.initialize()
            queue = run_jobs.RunJobs(store)
            queue.initialize()
            yield queue
        finally:
            db.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))


@pytest.fixture
def selection():
    return scenario_pb.RunScenarioRequest(scenario_id='vetted', portfolio_snapshot_id='p1', portfolio_sha256=b'p' * 32)


def test_unsupported_horizon_is_blocked_without_retry():
    rejected = run_jobs.RunAbort(grpc.StatusCode.INVALID_ARGUMENT, 'scenario_horizon_unavailable')
    assert run_jobs.outcome(rejected) == ('blocked', 'scenario_horizon_unavailable', '')


def test_data_pending_can_resume_past_normal_retry_limit(jobs, selection):
    run_id = uuid4()
    jobs.submit(run_id, selection, scenario_pb.RunScenarioRequest)

    def pending(*_):
        raise run_jobs.RunAbort(grpc.StatusCode.UNAVAILABLE, 'market_data_recovery_pending')

    worker = run_jobs.Workers.__new__(run_jobs.Workers)
    worker.jobs, worker.run, worker.proto = jobs, pending, scenario_pb.RunScenarioRequest
    for _ in range(run_jobs.ATTEMPTS + 1):
        claim = jobs.claim('ready')
        assert claim is not None
        worker.process('ready', *claim)
        assert jobs.status(run_id, selection.portfolio_sha256)[1:3] == ('queued', 'market_data_recovery_pending')
        with jobs.store.connect() as conn:
            conn.execute('UPDATE scenario_jobs SET available_at=now() WHERE run_id=%s', (run_id,))


def test_summary_counts_only_final_jobs_and_hides_details(jobs, selection):
    assert job_summary.summarize(jobs.store)["finished"] == 0
    outcomes = (
        ("blocked", "missing_market_data"), ("blocked", "missing_market_data"),
        ("failed", "scenario_agent_unavailable"), ("queued", "scenario_agent_unavailable"),
        ("preparing", ""), ("executing", ""), ("partial", ""), ("complete", ""),
    )
    with jobs.store.connect() as conn:
        for state, code in outcomes:
            conn.execute("""
                INSERT INTO scenario_jobs (run_id, portfolio_sha, request, lane, state, code, detail)
                VALUES (%s, %s, %s, 'agent', %s, %s, 'private detail')
            """, (uuid4(), selection.portfolio_sha256, selection.SerializeToString(), state, code))
    assert job_summary.summarize(jobs.store) == {
        "scope": "retained_async_jobs", "finished": 5,
        "outcomes": [
            {"state": "blocked", "code": "missing_market_data", "count": 2},
            {"state": "complete", "code": None, "count": 1},
            {"state": "failed", "code": "scenario_agent_unavailable", "count": 1},
            {"state": "partial", "code": None, "count": 1},
        ],
    }


def test_summary_cli(jobs, monkeypatch, capsys):
    monkeypatch.setenv('POSTGRES_PASSWORD', 'fixture')
    monkeypatch.setattr(report_store, 'ReportStore', lambda _: jobs.store)
    job_summary.main()
    assert json.loads(capsys.readouterr().out) == {'scope': 'retained_async_jobs', 'finished': 0, 'outcomes': []}
    monkeypatch.delenv('POSTGRES_PASSWORD')
    with pytest.raises(SystemExit, match='Cannot read scenario job summary'):
        job_summary.main()
    assert not capsys.readouterr().out


def test_accepted_key_is_replayed_after_a_lost_response(jobs, selection):
    run_id = uuid4()
    proto = type(selection)
    submitted = jobs.submit(run_id, selection, proto)
    restarted = run_jobs.RunJobs(jobs.store)
    assert restarted.submit(run_id, selection, proto) == submitted
    assert restarted.status(run_id, b'z' * 32) is None
    another = proto(scenario_id='other', portfolio_snapshot_id='p1', portfolio_sha256=b'p' * 32)
    with pytest.raises(run_jobs.SelectionConflict):
        restarted.submit(run_id, another, proto)
    assert restarted.claim('ready')[0] == run_id
    assert restarted.claim('ready') is None

    expired = proto(scenario_id='rec-fixture', portfolio_snapshot_id='p1', portfolio_sha256=b'p' * 32)
    rec_id = uuid4()
    assert restarted.submit(rec_id, expired, proto) is None  # Cache miss must never create a job.
    issued = proto.FromString(expired.SerializeToString())
    issued.recommendation_json = b'{"title":"Exact hypothesis"}'
    assert restarted.submit(rec_id, issued, proto) == restarted.submit(rec_id, expired, proto)


def test_dead_worker_is_replaced_and_cannot_publish(jobs, selection):
    run_id = uuid4()
    jobs.submit(run_id, selection, type(selection))
    *_, old_lease = jobs.claim('ready')
    jobs.update(run_id, old_lease, 'executing')
    with jobs.store.connect() as conn:
        conn.execute("UPDATE scenario_jobs SET lease_until = now() - interval '1 second'")
    _, _, attempt, new_lease = jobs.claim('ready')
    assert attempt == 2 and new_lease != old_lease
    report = report_pb.RunReport(report=scenario_pb.ScenarioReport(
        run_id=str(run_id), coverage=scenario_pb.Coverage(modeled_positions=1, total_positions=2)))
    with pytest.raises(run_jobs.LeaseLost):
        jobs.complete(run_id, old_lease, report)
    assert jobs.store.get(run_id) is None
    jobs.complete(run_id, new_lease, report)
    assert jobs.status(run_id, selection.portfolio_sha256)[1] == 'partial'
    assert report_pb.RunReport.FromString(jobs.store.get(run_id)) == report
    assert jobs.claim('ready') is None


def test_ready_lane_finishes_while_agent_lane_is_busy(jobs, selection):
    agent_started, release = Event(), Event()
    agent_id, ready_id = uuid4(), uuid4()
    custom = scenario_pb.RunScenarioRequest(custom_description='hypothesis', portfolio_snapshot_id='p1',
                                            portfolio_sha256=selection.portfolio_sha256)
    jobs.submit(agent_id, custom, type(selection))
    jobs.submit(ready_id, selection, type(selection))

    def run(chosen, run_id, context):
        if chosen.custom_description:
            agent_started.set()
            assert release.wait(5)
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, 'planning_gap:Нет котировки для SBER.')
        assert agent_started.wait(5)
        context.executing()
        context.persist(report_pb.RunReport(report=scenario_pb.ScenarioReport(run_id=run_id)))

    def wait(job, state):
        end = monotonic() + 4
        while monotonic() < end:
            status = jobs.status(job, selection.portfolio_sha256)
            if status[1] == state:
                return status
            sleep(.03)
        pytest.fail(f'{job} did not reach {state}')

    workers = run_jobs.Workers(jobs, run, type(selection))
    try:
        assert wait(ready_id, 'complete')
        assert jobs.status(agent_id, selection.portfolio_sha256)[1] == 'preparing'
        release.set()
        assert wait(agent_id, 'blocked')[2:5] == ('planning_gap', 'Нет котировки для SBER.', 1)
        assert jobs.store.get(agent_id) is None
    finally:
        release.set()
        workers.stop.set()
        for thread in workers.threads:
            thread.join(6)


def test_transient_retry_and_ready_deferral(jobs, selection):
    run_id = uuid4()
    jobs.submit(run_id, selection, type(selection))
    seen = []

    def run(_, __, context):
        seen.append(context.lane)
        if context.lane == 'ready':
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, 'module_preparation_required')
        context.abort(grpc.StatusCode.UNAVAILABLE, 'provider temporarily unavailable')

    workers = object.__new__(run_jobs.Workers)
    workers.jobs, workers.run, workers.proto = jobs, run, type(selection)
    workers.process('ready', *jobs.claim('ready'))
    assert jobs.status(run_id, selection.portfolio_sha256)[4:] == (0, 'agent')
    workers.process('agent', *jobs.claim('agent'))
    assert jobs.status(run_id, selection.portfolio_sha256)[1:3] == ('queued', 'scenario_agent_unavailable')
    with jobs.store.connect() as conn:
        conn.execute('UPDATE scenario_jobs SET available_at = now()')
    workers.process('agent', *jobs.claim('agent'))
    assert jobs.status(run_id, selection.portfolio_sha256)[1:5] == ('failed', 'scenario_agent_unavailable', '', 2)
    assert seen == ['ready', 'agent', 'agent']
