"""Durable, narrowly scoped recovery of historical MOEX equity closes."""

import argparse
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import requests
from catalog import CATALOG

LOG = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS close_jobs (
  ticker TEXT NOT NULL, day TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'search',
  attempt INTEGER NOT NULL DEFAULT 0, due REAL NOT NULL DEFAULT 0,
  lease TEXT, until REAL NOT NULL DEFAULT 0, candidate TEXT, search_sha256 TEXT,
  verify_sha256 TEXT, reason TEXT, PRIMARY KEY (ticker, day)
);
CREATE TABLE IF NOT EXISTS published_closes (
  ticker TEXT NOT NULL, day TEXT NOT NULL, available TEXT NOT NULL,
  value TEXT NOT NULL, source TEXT NOT NULL, search_sha256 TEXT NOT NULL,
  verify_sha256 TEXT NOT NULL, PRIMARY KEY (ticker, day)
);
"""
MAX_ATTEMPTS = 4
HISTORY_START = date(2022, 1, 1)


def configured_path():
    value = os.getenv('MARKET_CLOSE_RECOVERY_DB')
    return Path(value) if value and not os.getenv('MARKET_DATA_HISTORY_SHA256') else None


def source_url(ticker):
    spec = CATALOG.get(f'moex.close.{ticker}', {})
    if not re.fullmatch(r'[A-Z][A-Z0-9_]{0,23}', ticker) or spec.get('params', {}).get('kind') != 'share':
        raise ValueError('unsupported MOEX instrument')
    return f'https://iss.moex.com/iss/history/engines/stock/markets/shares/boards/TQBR/securities/{ticker}.json'


def fetch(ticker, day):
    """Fetch an allowlisted first-party endpoint; no redirects or supplied URLs."""
    url = source_url(ticker)
    start = max(HISTORY_START, day - timedelta(days=14))
    started = time.monotonic()
    with requests.get(url, params={'from': start.isoformat(), 'till': day.isoformat(), 'iss.only': 'history,history.cursor',
                                   'history.columns': 'TRADEDATE,SECID,BOARDID,CLOSE,CURRENCYID'},
                      allow_redirects=False, stream=True, timeout=(3, 5)) as res:
        if res.status_code != 200:
            raise requests.HTTPError('MOEX unexpected HTTP status')
        raw = bytearray()
        for chunk in res.iter_content(8192):
            raw.extend(chunk)
            if len(raw) > 65536 or time.monotonic() - started > 15:
                raise ValueError('MOEX response exceeded limits')
    payload = json.loads(raw, parse_float=Decimal)
    history = payload['history']
    required = ('TRADEDATE', 'SECID', 'BOARDID', 'CLOSE', 'CURRENCYID')
    columns = history['columns']
    if len(set(columns)) != len(columns) or not set(required).issubset(columns):
        raise ValueError('invalid MOEX columns')
    cursor = payload['history.cursor']
    if len(cursor['data']) != 1:
        raise ValueError('missing MOEX cursor')
    pagination = dict(zip(cursor['columns'], cursor['data'][0], strict=True))
    if pagination.get('INDEX') != 0 or pagination.get('TOTAL') != len(history['data']) or len(history['data']) > 15:
        raise ValueError('incomplete MOEX response')
    rows = {}
    for row in history['data']:
        observed, sec, board, close, currency = (row[columns.index(key)] for key in required)
        observed = date.fromisoformat(observed)
        if sec != ticker or board != 'TQBR' or currency not in ('SUR', 'RUB') or not start <= observed <= day:
            raise ValueError('MOEX instrument, board, currency or date mismatch')
        if close is None:
            continue
        if type(close) not in (int, Decimal) or not Decimal(close).is_finite() or not Decimal('0.000000001') <= close <= 1_000_000_000:
            raise ValueError('invalid MOEX close')
        key = observed.isoformat()
        if key in rows:
            raise ValueError('duplicate MOEX close')
        rows[key] = format(Decimal(close).normalize(), 'f')
    if day.isoformat() not in rows or len(rows) < 2:
        return None, hashlib.sha256(raw).hexdigest()
    return json.dumps(rows, sort_keys=True, separators=(',', ':')), hashlib.sha256(raw).hexdigest()


class Store:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=3)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('PRAGMA synchronous=FULL')
            with conn:
                yield conn
        finally:
            conn.close()

    def initialize(self):
        with self.connect() as conn:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.executescript(SCHEMA)

    def enqueue(self, ticker, day, cutoff):
        source_url(ticker)
        if not HISTORY_START < day < cutoff or day >= date.today():
            return 'unsupported'
        with self.connect() as conn:
            conn.execute('INSERT OR IGNORE INTO close_jobs(ticker, day) VALUES(?, ?)', (ticker, day.isoformat()))
            conn.execute("""UPDATE close_jobs SET state='search', attempt=0, due=0, reason=NULL,
                         candidate=NULL, search_sha256=NULL, verify_sha256=NULL
                         WHERE ticker=? AND day=? AND state='failed' AND due<=?""",
                         (ticker, day.isoformat(), time.time()))
            return conn.execute('SELECT state FROM close_jobs WHERE ticker=? AND day=?',
                                (ticker, day.isoformat())).fetchone()['state']

    def claim(self, role, now, lease_seconds):
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute("""UPDATE close_jobs SET state='failed', reason='attempts_exhausted', lease=NULL,
                         until=0, due=? WHERE state=? AND attempt>=? AND until<=? AND due<=?""",
                         (now + 600, role, MAX_ATTEMPTS, now, now))
            return conn.execute("""UPDATE close_jobs SET lease=?, until=?, attempt=attempt+1
                WHERE (ticker, day)=(SELECT ticker, day FROM close_jobs WHERE state=? AND due<=? AND until<=?
                    AND attempt<? ORDER BY due, ticker, day LIMIT 1) RETURNING *""",
                (str(uuid.uuid4()), now + lease_seconds, role, now, now, MAX_ATTEMPTS)).fetchone()

    def finish(self, job, now, candidate=None, digest=None, *, unavailable=False):
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            ident = (job['ticker'], job['day'], job['state'], job['lease'])
            if not conn.execute('SELECT 1 FROM close_jobs WHERE ticker=? AND day=? AND state=? AND lease=? AND until>?',
                                (*ident, now)).fetchone():
                return False
            state, reason, due = job['state'], None, 0
            attempt = job['attempt']
            if unavailable:
                if attempt >= MAX_ATTEMPTS:
                    state, reason, due = 'failed', 'source_unavailable', now + 600
                else:
                    due = now + 2 ** attempt
            elif state == 'search':
                state, attempt = ('verify', 0) if candidate is not None else ('rejected', attempt)
                reason = None if candidate is not None else 'source_has_no_close_pair'
                conn.execute('UPDATE close_jobs SET candidate=?, search_sha256=? WHERE ticker=? AND day=?',
                             (candidate, digest, *ident[:2]))
            else:
                conn.execute('UPDATE close_jobs SET verify_sha256=? WHERE ticker=? AND day=?', (digest, *ident[:2]))
                if candidate is None or candidate != job['candidate']:
                    state, reason = 'rejected', 'independent_read_mismatch'
                else:
                    rows = json.loads(candidate)
                    conflicts = [day for day, value in rows.items() if conn.execute(
                        'SELECT 1 FROM published_closes WHERE ticker=? AND day=? AND value<>?',
                        (job['ticker'], day, value)).fetchone()]
                    if conflicts:
                        state, reason = 'rejected', 'published_observation_conflict'
                    else:
                        conn.executemany('INSERT OR IGNORE INTO published_closes VALUES (?, ?, ?, ?, ?, ?, ?)',
                                         [(job['ticker'], day, (date.fromisoformat(day) + timedelta(days=1)).isoformat(),
                                           value, source_url(job['ticker']), job['search_sha256'], digest)
                                          for day, value in rows.items()])
                        state = 'published'
            conn.execute('UPDATE close_jobs SET state=?, reason=?, attempt=?, due=?, lease=NULL, until=0 '
                         'WHERE ticker=? AND day=?', (state, reason, attempt, due, *ident[:2]))
        return True

    def observations(self, cutoff):
        if not self.path.is_file():
            return {}
        # One SQLite snapshot per archive open; no provider access on the reader path.
        with self.connect() as conn:
            conn.execute('PRAGMA query_only=ON')
            rows = conn.execute('SELECT * FROM published_closes WHERE available<=? ORDER BY ticker,day',
                                (cutoff.isoformat(),)).fetchall()
        result = {}
        for row in rows:
            result.setdefault(f'moex.close.{row["ticker"]}', []).append(dict(row))
        return result


def work_once(store, role, *, clock=time.time, reader=fetch):
    job = store.claim(role, clock(), 45)
    if job is None:
        return False
    try:
        candidate, digest = reader(job['ticker'], date.fromisoformat(job['day']))
    except (requests.RequestException, ValueError, KeyError, TypeError, IndexError, InvalidOperation) as exc:
        LOG.warning('MOEX %s failed: %s', role, type(exc).__name__)
        store.finish(job, clock(), unavailable=True)
    else:
        store.finish(job, clock(), candidate, digest)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role', choices=('search', 'verify'))
    role = parser.parse_args().role
    logging.basicConfig(level=logging.INFO)
    store = Store(Path(os.environ['MARKET_CLOSE_RECOVERY_DB']))
    initialized = False
    while True:
        try:
            if not initialized:
                store.initialize()
                initialized = True
            if work_once(store, role):
                continue
        except sqlite3.Error as exc:
            LOG.warning('Close queue I/O: %s', type(exc).__name__)
        time.sleep(0.5)


if __name__ == '__main__':
    main()
