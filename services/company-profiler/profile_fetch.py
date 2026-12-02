"""Fetch missing public instrument metadata without blocking scenario discovery."""

import json
import logging
import re
import ssl
from collections import OrderedDict
from datetime import UTC, datetime
from queue import Full, Queue
from threading import Lock, Thread
from time import monotonic
from urllib.request import HTTPRedirectHandler, HTTPSHandler, build_opener

import psycopg

LOG = logging.getLogger(__name__)
TICKER = re.compile(r"[A-Z0-9._-]{1,24}")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class MoexMetadata:
    def __init__(self, *, cafile=None, opener=None):
        context = ssl.create_default_context()
        if cafile:
            context.load_verify_locations(cafile=cafile)
        self.opener = opener or build_opener(NoRedirect(), HTTPSHandler(context=context))

    def __call__(self, uid, ticker, kind):
        if not TICKER.fullmatch(ticker) or kind not in {"share", "bond"}:
            return None
        source = f"https://iss.moex.com/iss/securities/{ticker}.json?iss.meta=off&iss.only=description,boards"
        with self.opener.open(source, timeout=5) as response:
            raw = response.read(256 * 1024 + 1)
        if not 0 < len(raw) <= 256 * 1024:
            raise ValueError("unexpected MOEX response size")
        data = json.loads(raw)
        description = data["description"]
        rows = [dict(zip(description["columns"], row, strict=True)) for row in description["data"]]
        fields = {row["name"]: row["value"] for row in rows}
        group, market = ("stock_shares", "shares") if kind == "share" else ("stock_bonds", "bonds")
        boards = data["boards"]
        if (fields.get("SECID") != ticker or fields.get("GROUP") != group
                or not any(row.get("secid") == ticker and row.get("engine") == "stock" and row.get("market") == market
                           for row in (dict(zip(boards["columns"], r, strict=True)) for r in boards["data"]))):
            return None
        keys = {"NAME": "name", "ISIN": "isin", "TYPE": "security_type", "REGNUMBER": "registration_number"}
        if kind == "bond":
            keys |= {"MATDATE": "maturity_date", "FACEVALUE": "face_value", "FACEUNIT": "face_currency",
                     "COUPONPERCENT": "coupon_percent"}
        metadata = {dest: fields[key] for key, dest in keys.items() if isinstance(fields.get(key), str) and fields[key]}
        issuer_id = str(fields.get("EMITTER_ID", ""))
        if re.fullmatch(r"[1-9][0-9]{0,11}", issuer_id):
            metadata["moex_emitter_id"] = issuer_id
        if not {"name", "isin", "security_type"} <= metadata.keys():
            return None
        return {"instrument_uid": uid, "ticker": ticker, "instrument_type": kind, "version": 1,
                "available_at": datetime.now(UTC).isoformat(), "source_url": source,
                "market_metadata": metadata, "factors": {}}


class ProfileQueue:
    def __init__(self, store, provider, *, retry_after=600):
        self.store, self.provider, self.retry_after = store, provider, retry_after
        self.jobs = Queue(maxsize=256)
        self.lock = Lock()
        self.pending = set()
        self.retry = OrderedDict()
        self.worker = Thread(target=self._work, name="issuer-profile-fetch", daemon=True)
        self.worker.start()

    def submit(self, uid, ticker, kind):
        key = (uid, ticker, kind)
        if not TICKER.fullmatch(ticker):
            return
        with self.lock:
            if key in self.pending or self.retry.get(key, 0) > monotonic():
                return
            try:
                self.jobs.put_nowait(key)
            except Full:
                return
            self.pending.add(key)

    def _work(self):
        while True:
            key = self.jobs.get()
            try:
                uid, ticker, kind = key
                if not self.store.exists(uid):
                    profile = self.provider(uid, ticker, kind)
                    if profile is not None:
                        self.store.ingest_if_missing(profile)
                        LOG.info("Instrument profile ready: %s (%s)", ticker, kind)
            except (OSError, ValueError, KeyError, TypeError, RecursionError, psycopg.Error) as exc:
                # A provider/database failure must not stop subsequent instruments.
                LOG.warning("Instrument profile fetch failed (%s)", type(exc).__name__)
            finally:
                with self.lock:
                    self.pending.discard(key)
                    self.retry[key] = monotonic() + self.retry_after
                    self.retry.move_to_end(key)
                    if len(self.retry) > 1024:
                        self.retry.popitem(last=False)
                self.jobs.task_done()
