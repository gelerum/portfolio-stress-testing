"""PostgreSQL run queue. The report and terminal success share one transaction."""

import json
import logging
import time
from threading import Event, Thread
from uuid import uuid4

import grpc

LOG = logging.getLogger(__name__)
ATTEMPTS = 2
DATA_ATTEMPTS = 30
BUDGET = {"ready": 120, "agent": 570}
STATUS = "run_id, state, code, detail, attempt, lane"
ACTIVE = "state IN ('preparing', 'executing')"
FENCE = f"run_id = %s AND lease = %s AND lease_until > now() AND {ACTIVE}"


class SelectionConflict(Exception):
    pass


class LeaseLost(Exception):
    pass


class RunAbort(Exception):
    def __init__(self, status, detail):
        self.status = status
        self.detail = detail or ""


def outcome(exc):
    detail = exc.detail
    if exc.status == grpc.StatusCode.FAILED_PRECONDITION:
        if detail.startswith("planning_gap:"):
            explanation = detail.removeprefix("planning_gap:")
            if 0 < len(explanation) <= 1500 and explanation.isprintable():
                return "blocked", "planning_gap", explanation
        if detail in {"module_review_failed", "recommendation_plan_unavailable", "portfolio_snapshot_changed"}:
            return "blocked", detail, ""
        if detail == "market snapshot unavailable" or detail.startswith("baseline outside the allowed window:"):
            return "blocked", "missing_market_data", ""
        if detail.startswith("module "):
            return "blocked", "admitted_module_missing", ""
    if exc.status == grpc.StatusCode.NOT_FOUND:
        return "blocked", "custom_template_unavailable" if detail == "custom_template_unavailable" else "unsupported_scenario", ""
    if exc.status == grpc.StatusCode.INVALID_ARGUMENT and detail in {
        "custom_needs_parameters", "custom_shock_out_of_range", "custom_model_unavailable",
        "scenario_horizon_unavailable",
    }:
        return "blocked", detail, ""
    if exc.status == grpc.StatusCode.UNAVAILABLE:
        if detail == 'market_data_recovery_pending':
            return 'data_pending', detail, ''
        if detail == 'market_data_recovery_failed':
            return 'failed', detail, ''
        if detail == 'module_preparation_rate_limited':
            return 'retry', detail, ''
    if exc.status in {grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.RESOURCE_EXHAUSTED,
                      grpc.StatusCode.DEADLINE_EXCEEDED}:
        return "retry", "scenario_agent_timeout" if exc.status == grpc.StatusCode.DEADLINE_EXCEEDED else "scenario_agent_unavailable", ""
    return "failed", "scenario_agent_error", ""


class RunJobs:
    def __init__(self, store):
        self.store = store

    def initialize(self):
        with self.store.connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(480402)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS scenario_jobs (
                    run_id uuid PRIMARY KEY,
                    portfolio_sha bytea NOT NULL,
                    request bytea NOT NULL,
                    lane text NOT NULL,
                    state text NOT NULL DEFAULT 'queued',
                    code text NOT NULL DEFAULT '',
                    detail text NOT NULL DEFAULT '',
                    attempt int NOT NULL DEFAULT 0,
                    lease uuid,
                    lease_until timestamptz,
                    available_at timestamptz NOT NULL DEFAULT now()
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS scenario_jobs_pending ON scenario_jobs (lane, available_at)
                WHERE state IN ('queued', 'preparing', 'executing')
            """)

    def submit(self, run_id, selection, proto):
        ready = bool(selection.scenario_id and not selection.scenario_id.startswith('rec-'))
        if selection.recommendation_json:
            try:
                ready = json.loads(selection.recommendation_json)['title'].startswith('Прямой стресс цены акций: ')
            except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
                pass  # The planner, not the queue, validates the selected hypothesis.
        lane = 'ready' if ready else 'agent'
        lookup = selection.scenario_id.startswith("rec-") and not selection.recommendation_json
        payload = selection.SerializeToString(deterministic=True)
        with self.store.connect() as conn:
            if not lookup:
                conn.execute("""
                    INSERT INTO scenario_jobs (run_id, portfolio_sha, request, lane) VALUES (%s, %s, %s, %s)
                    ON CONFLICT (run_id) DO NOTHING
                """, (run_id, selection.portfolio_sha256, payload, lane))
            row = conn.execute(f"SELECT {STATUS}, request FROM scenario_jobs WHERE run_id = %s", (run_id,)).fetchone()
            if row is None:
                return None
            previous = proto.FromString(row[-1])
            if lookup:
                previous.ClearField("recommendation_json")
            if previous != selection:
                raise SelectionConflict
            return row[:-1]

    def status(self, run_id, digest):
        with self.store.connect() as conn:
            return conn.execute(f"SELECT {STATUS} FROM scenario_jobs WHERE run_id = %s AND portfolio_sha = %s",
                                (run_id, digest)).fetchone()

    def claim(self, lane):
        lease = uuid4()
        limit = "CASE WHEN code = 'market_data_recovery_pending' THEN %s ELSE %s END"
        with self.store.connect() as conn:
            conn.execute(f"""
                UPDATE scenario_jobs SET state = 'failed', code = 'scenario_agent_timeout', lease = NULL
                WHERE lane = %s AND {ACTIVE} AND lease_until <= now() AND attempt >= ({limit})
            """, (lane, DATA_ATTEMPTS, ATTEMPTS))
            row = conn.execute(f"""
                WITH next_job AS (
                    SELECT run_id FROM scenario_jobs WHERE lane = %s AND attempt < ({limit}) AND
                    ((state = 'queued' AND available_at <= now()) OR ({ACTIVE} AND lease_until <= now()))
                    ORDER BY available_at, run_id LIMIT 1 FOR UPDATE SKIP LOCKED
                )
                UPDATE scenario_jobs AS job SET state = 'preparing', lease = %s, attempt = attempt + 1,
                    lease_until = now() + %s * interval '1 second'
                FROM next_job WHERE job.run_id = next_job.run_id
                RETURNING job.run_id, job.request, job.attempt
            """, (lane, DATA_ATTEMPTS, ATTEMPTS, lease, BUDGET[lane] + 30)).fetchone()
        return (*row, lease) if row else None

    def update(self, run_id, lease, state, code="", detail="", delay=0, lane=None):
        with self.store.connect() as conn:
            row = conn.execute(f"""
                UPDATE scenario_jobs SET state = %s, code = %s, detail = %s,
                    lane = COALESCE(%s, lane), attempt = CASE WHEN %s::text IS NULL THEN attempt ELSE 0 END,
                    lease = CASE WHEN %s = 'executing' THEN lease ELSE NULL END,
                    available_at = now() + %s * interval '1 second' WHERE {FENCE} RETURNING run_id
            """, (state, code, detail, lane, lane, state, delay, run_id, lease)).fetchone()
            if row is None:
                raise LeaseLost

    def complete(self, run_id, lease, report):
        coverage = report.report.coverage
        state = "partial" if (report.report.HasField("issuer_interest") or report.report.HasField("tanker_flow")
                              or report.report.HasField("stated_transfers") or report.report.HasField("gas_capacity")
                              or report.report.HasField("tanker_sensitivity") or report.report.HasField("fixed_base_cost")
                              or report.report.HasField("scoped_quantity") or report.report.HasField("cohort_sensitivity")
                              or report.report.HasField("conditional_metric") or
                              coverage.modeled_positions < coverage.total_positions) else "complete"
        with self.store.connect() as conn:
            row = conn.execute(f"""
                UPDATE scenario_jobs SET state = %s, code = '', detail = '', lease = NULL
                WHERE {FENCE} RETURNING run_id
            """, (state, run_id, lease)).fetchone()
            if row is None:
                raise LeaseLost
            conn.execute("INSERT INTO run_reports (run_id, payload) VALUES (%s, %s)",
                         (run_id, report.SerializeToString(deterministic=True)))


class JobContext:
    def __init__(self, jobs, run_id, lease, lane):
        self.jobs, self.run_id, self.lease, self.lane = jobs, run_id, lease, lane
        self.deadline = time.monotonic() + BUDGET[lane]

    def time_remaining(self):
        return self.deadline - time.monotonic()

    def is_active(self):
        return self.time_remaining() > 0

    def abort(self, status, detail):
        raise RunAbort(status, detail)

    def executing(self):
        if not self.is_active():
            self.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "run deadline exceeded")
        self.jobs.update(self.run_id, self.lease, "executing")

    def persist(self, report):
        if not self.is_active():
            self.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "run deadline exceeded")
        self.jobs.complete(self.run_id, self.lease, report)


class Workers:
    def __init__(self, jobs, run, proto):
        self.stop = Event()
        self.jobs, self.run, self.proto = jobs, run, proto
        self.threads = [Thread(target=self.loop, args=(lane,), daemon=True, name=f"runs-{lane}") for lane in BUDGET]
        for thread in self.threads:
            thread.start()

    def loop(self, lane):
        while not self.stop.is_set():
            try:
                job = self.jobs.claim(lane)
                if job:
                    self.process(lane, *job)
                    continue
            except LeaseLost:
                LOG.info("Run attempt no longer owns its lease")
            except Exception:
                LOG.exception("Run queue unavailable; will poll again")
            self.stop.wait(1)

    def process(self, lane, run_id, payload, attempt, lease):
        context = JobContext(self.jobs, run_id, lease, lane)
        try:
            self.run(self.proto.FromString(payload), str(run_id), context)
        except LeaseLost:
            raise
        except RunAbort as exc:
            if lane == "ready" and exc.detail == "module_preparation_required":
                self.jobs.update(run_id, lease, "queued", lane="agent")
                return
            state, code, detail = outcome(exc)
            delay = 0
            if state == 'data_pending':
                state = 'queued' if attempt < DATA_ATTEMPTS else 'failed'
                delay = 5 if state == 'queued' else 0
            elif state == 'retry':
                state = 'queued' if attempt < ATTEMPTS else 'failed'
                delay = 2 ** attempt if state == 'queued' else 0
            self.jobs.update(run_id, lease, state, code, detail, delay=delay)
        except Exception:
            LOG.exception("Run %s could not finish", run_id)
            self.jobs.update(run_id, lease, "failed", "scenario_agent_error")
