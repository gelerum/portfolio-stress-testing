"""Immutable, run-keyed PostgreSQL storage for assembled block 04 reports."""

from uuid import UUID

import grpc
import psycopg

from .result_delivery import pb

rpc = grpc.services("result_delivery/v1/report.proto")


class ReportConflict(Exception):
    pass


class ReportStore:
    def __init__(self, password):
        self.password = password

    def connect(self):
        # libpq reads PGHOST, PGPORT, PGDATABASE and PGUSER from the service environment.
        return psycopg.connect(password=self.password, connect_timeout=5)

    def initialize(self):
        with self.connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(480401)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS run_reports (
                    run_id uuid PRIMARY KEY,
                    payload bytea NOT NULL,
                    created_at timestamptz NOT NULL DEFAULT now()
                )
            """)

    def save(self, run_id, payload):
        with self.connect() as conn:
            inserted = conn.execute("""
                INSERT INTO run_reports (run_id, payload) VALUES (%s, %s)
                ON CONFLICT (run_id) DO NOTHING RETURNING run_id
            """, (run_id, payload)).fetchone()
            if inserted is not None:
                return True
            # At READ COMMITTED this statement also sees a concurrent winning insert.
            identical, = conn.execute(
                "SELECT payload = %s FROM run_reports WHERE run_id = %s", (payload, run_id)
            ).fetchone()
            if not identical:
                raise ReportConflict
            return False

    def get(self, run_id):
        with self.connect() as conn:
            row = conn.execute("SELECT payload FROM run_reports WHERE run_id = %s", (run_id,)).fetchone()
        return row[0] if row is not None else None


class ReportService(rpc.ReportStoreServicer):
    def __init__(self, store, authorize):
        self.store = store
        self.authorize = authorize

    @staticmethod
    def run_id(value, context):
        try:
            return UUID(value)
        except ValueError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "run_id must be a UUID")

    def SaveReport(self, request, context):
        self.authorize(context)
        run_id = self.run_id(request.context.run_id, context)
        tanker = request.report.HasField("tanker_flow")
        if (not request.base.result.days or not request.stress.result.days
                or (not request.report.tanker_flow.days if tanker else not request.report.series)
                or (tanker and (request.report.series or not request.context.HasField("tanker_flow")))
                or not request.context.scenario_id or request.report.scenario_id != request.context.scenario_id):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected a completed run report")
        return self.persist(request, run_id, context)

    def persist(self, request, run_id, context):
        try:
            created = self.store.save(run_id, request.SerializeToString(deterministic=True))
        except ReportConflict:
            context.abort(grpc.StatusCode.ALREADY_EXISTS, "run_id already belongs to a different report")
        except psycopg.OperationalError:
            context.abort(grpc.StatusCode.UNAVAILABLE, "run results database unavailable")
        return pb.SaveReceipt(run_id=str(run_id), created=created)

    def GetReport(self, request, context):
        self.authorize(context)
        return self.read(request.run_id, context)

    def read(self, value, context):
        run_id = self.run_id(value, context)
        try:
            payload = self.store.get(run_id)
        except psycopg.OperationalError:
            context.abort(grpc.StatusCode.UNAVAILABLE, "run results database unavailable")
        if payload is None:
            context.abort(grpc.StatusCode.NOT_FOUND, "run report not found")
        return pb.RunReport.FromString(payload)
