"""Own dated issuer profile versions in PostgreSQL."""

import psycopg
from company_profile import _timestamp, validate_profile
from psycopg.types.json import Jsonb

SCHEMA = """
CREATE TABLE IF NOT EXISTS company_profiles (
    uid text NOT NULL,
    ticker text NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    available_at timestamptz NOT NULL,
    profile jsonb NOT NULL,
    PRIMARY KEY (uid, version)
);
CREATE INDEX IF NOT EXISTS company_profiles_lookup
    ON company_profiles (uid, ticker, available_at DESC, version DESC);
"""


class ProfileStore:
    def initialize(self):
        with psycopg.connect() as conn:
            conn.execute(SCHEMA)

    def ingest(self, profiles):
        with psycopg.connect() as conn:
            for profile in profiles:
                validate_profile(profile)
                uid, version = profile["instrument_uid"], profile["version"]
                inserted = conn.execute("""
                    INSERT INTO company_profiles (uid, ticker, version, available_at, profile)
                    VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING version
                """, (uid, profile["ticker"], version, _timestamp(profile["available_at"]), Jsonb(profile)))
                if inserted.fetchone() is None:
                    stored, = conn.execute("SELECT profile FROM company_profiles WHERE uid=%s AND version=%s",
                                           (uid, version)).fetchone()
                    if stored != profile:
                        raise ValueError(f"different profile already stored for {uid}@{version}")

    def exists(self, uid):
        with psycopg.connect() as conn:
            found, = conn.execute("SELECT EXISTS (SELECT 1 FROM company_profiles WHERE uid=%s)", (uid,)).fetchone()
        return found

    def ingest_if_missing(self, profile):
        validate_profile(profile)
        uid = profile["instrument_uid"]
        with psycopg.connect() as conn:
            inserted = conn.execute("""
                INSERT INTO company_profiles (uid, ticker, version, available_at, profile)
                SELECT %s, %s, %s, %s, %s WHERE NOT EXISTS (SELECT 1 FROM company_profiles WHERE uid = %s)
                ON CONFLICT DO NOTHING RETURNING version
            """, (uid, profile["ticker"], profile["version"], _timestamp(profile["available_at"]),
                  Jsonb(profile), uid)).fetchone()
        return inserted is not None

    def read(self, instruments, as_of):
        with psycopg.connect() as conn:
            rows = conn.execute("""
                SELECT DISTINCT ON (p.uid) p.uid, p.profile
                FROM company_profiles p
                JOIN unnest(%s::text[], %s::text[]) AS q(uid, ticker) USING (uid, ticker)
                WHERE p.available_at <= %s
                ORDER BY p.uid, p.available_at DESC, p.version DESC
            """, (list(instruments), list(instruments.values()), as_of)).fetchall()
        selected = dict(rows)
        for profile in selected.values():
            if "metadata_captured_at" in profile and _timestamp(profile["metadata_captured_at"]) > as_of:
                profile.pop("metadata_captured_at")
                profile.pop("instrument_name", None)
        return selected
