"""Append-only module library and run-scoped admission in PostgreSQL."""

import hashlib
import json
import re
from dataclasses import dataclass
from importlib.resources import files
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from simulation_engine import SimulationError
from simulation_engine.documents import read_module


class RegistryError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class Ref:
    id: str
    version: int
    sha256: bytes

    def __post_init__(self):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", self.id):
            raise RegistryError("INVALID_ARGUMENT", "invalid module id")
        if not 1 <= self.version <= 2_147_483_647 or len(self.sha256) != 32:
            raise RegistryError("INVALID_ARGUMENT", "exact version and SHA-256 required")


@dataclass(frozen=True, slots=True)
class Version:
    ref: Ref
    yaml: bytes
    status: str


_VERSION = """
    SELECT v.yaml, v.origin_run_id,
        CASE WHEN EXISTS (SELECT FROM module_approvals a WHERE (a.module_id, a.version) = (v.module_id, v.version))
                 THEN 'DEVELOPER_APPROVED'
             WHEN EXISTS (SELECT FROM module_reviews r WHERE (r.module_id, r.version) = (v.module_id, v.version) AND passed)
                 THEN 'AUTO_VERIFIED'
             ELSE 'UNVERIFIED' END
    FROM module_versions v WHERE (v.module_id, v.version, v.sha256) = (%s, %s, %s)
"""


def _lookup(conn, ref: Ref):
    row = conn.execute(_VERSION, (ref.id, ref.version, ref.sha256)).fetchone()
    if row is None:
        raise RegistryError("NOT_FOUND", "module version and digest not found")
    yaml, run_id, status = row
    return Version(ref, yaml, status), run_id


def _evidence(raw: str):
    def reject_constant(_):
        raise ValueError

    try:
        if len(raw.encode("utf-8")) > 256 * 1024:
            raise ValueError
        value = json.loads(raw, parse_constant=reject_constant)
        if not isinstance(value, dict):
            raise ValueError
        # Validate re-encoding, including float overflow, NUL and malformed Unicode.
        normalized = json.dumps(value, allow_nan=False, ensure_ascii=False).encode()
        if b"\\u0000" in normalized:
            raise ValueError
    except (ValueError, RecursionError):
        raise RegistryError("INVALID_ARGUMENT", "evidence must be a valid JSON object of at most 256 KiB") from None
    return value


class Store:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    def initialize(self):
        with self.pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(834528290401)")
            conn.execute(files("t_module_registry").joinpath("schema.sql").read_text(encoding="utf-8"))

    def register(self, yaml: bytes, origin_run_id: UUID) -> Version:
        try:
            document = read_module(yaml)
        except SimulationError as exc:
            raise RegistryError("INVALID_ARGUMENT", str(exc)) from None
        ref = Ref(document.id, document.version, hashlib.sha256(yaml).digest())
        with self.pool.connection() as conn:
            conn.execute(
                "INSERT INTO module_versions (module_id, version, yaml, origin_run_id) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (module_id, version) DO NOTHING",
                (ref.id, ref.version, yaml, origin_run_id),
            )
            try:
                existing, original = _lookup(conn, ref)
            except RegistryError:
                raise RegistryError("ALREADY_EXISTS", "version already registered with different content") from None
            if original != origin_run_id or existing.yaml != yaml:
                raise RegistryError("ALREADY_EXISTS", "version already registered by another run")
            return existing

    def get_for_review(self, ref: Ref) -> Version:
        with self.pool.connection() as conn:
            return _lookup(conn, ref)[0]

    def record_review(self, ref: Ref, passed: bool, evidence: str, reviewer: str) -> UUID:
        review_id = uuid4()
        payload = _evidence(evidence)
        with self.pool.connection() as conn:
            _lookup(conn, ref)
            conn.execute(
                "INSERT INTO module_reviews (review_id, module_id, version, reviewer, passed, evidence) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (review_id, ref.id, ref.version, reviewer, passed, Jsonb(payload)),
            )
        return review_id

    def approve(self, ref: Ref, review_id: UUID, approver: str) -> Version:
        with self.pool.connection() as conn:
            _lookup(conn, ref)
            admitted = conn.execute(
                "SELECT FROM module_reviews WHERE (module_id, version, review_id) = (%s, %s, %s) AND passed",
                (ref.id, ref.version, review_id),
            ).fetchone()
            if admitted is None:
                raise RegistryError("FAILED_PRECONDITION", "approval requires a passed review of this exact version")
            conn.execute(
                "INSERT INTO module_approvals (module_id, version, review_id, approver) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (module_id, version) DO NOTHING",
                (ref.id, ref.version, review_id, approver),
            )
            original = conn.execute(
                "SELECT review_id FROM module_approvals WHERE (module_id, version) = (%s, %s)",
                (ref.id, ref.version),
            ).fetchone()
            if original != (review_id,):
                raise RegistryError("ALREADY_EXISTS", "version was approved against another review")
            return _lookup(conn, ref)[0]

    def find_approved(self, module_id: str, before_version: int = 0) -> list[Ref]:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", module_id) or not 0 <= before_version <= 2_147_483_648:
            raise RegistryError("INVALID_ARGUMENT", "invalid module id or version cursor")
        with self.pool.connection() as conn:
            rows = conn.execute(
                "SELECT v.version, v.sha256 FROM module_versions v JOIN module_approvals a "
                "USING (module_id, version) WHERE module_id = %s AND version < %s ORDER BY version DESC LIMIT 32",
                (module_id, before_version or 2_147_483_648),
            ).fetchall()
        return [Ref(module_id, version, digest) for version, digest in rows]

    def resolve(self, ref: Ref, run_id: UUID) -> Version:
        with self.pool.connection() as conn:
            version, origin = _lookup(conn, ref)
        if version.status == "DEVELOPER_APPROVED" or (version.status == "AUTO_VERIFIED" and run_id == origin):
            return version
        raise RegistryError("FAILED_PRECONDITION", "module version is not admitted for this run")
