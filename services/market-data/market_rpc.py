"""Read-only internal gRPC access to the point-in-time archive."""

import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from math import isfinite
from pathlib import Path

import grpc
from close_recovery import Store, configured_path, source_url
from engine_snapshot import Binding, SnapshotUnavailable, prepare_engine_inputs
from history import (
    HISTORY_START,
    HistoryUnavailable,
    NoDataAsOf,
    open_history,
    read_series,
)
from web_discovery import DATASET, ReferenceRecovery

pb, rpc = grpc.protos_and_services("market_data/v1/market.proto")
LOG = logging.getLogger(__name__)
MAX_SNAPSHOT = 8 * 1024 * 1024
RPC_LIMIT = 9 * 1024 * 1024


class MarketData(rpc.MarketDataServicer):
    def __init__(self, snapshot_token, probe_token):
        if snapshot_token == probe_token or not all(re.fullmatch(r"[A-Za-z0-9]{32,}", t)
                                                  for t in (snapshot_token, probe_token)):
            raise ValueError("configure distinct Market Data capabilities")
        self.snapshot_auth = "Bearer " + snapshot_token
        self.probe_auth = "Bearer " + probe_token
        self.references = ReferenceRecovery(
            Path(os.getenv("MARKET_REFERENCE_ARCHIVE", "data/verified-references.sqlite3")),
            os.getenv("SEARXNG_URL"), os.getenv("SEARXNG_API_KEY"), os.getenv("SEARXNG_AUTH", "x-api-key"))

    @staticmethod
    def _authorize(context, expected):
        auth = [value for key, value in context.invocation_metadata() if key == "authorization"]
        if len(auth) != 1 or not auth[0].isascii() or not hmac.compare_digest(auth[0], expected):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Market Data capability required")

    def CheckArchive(self, request, context):
        self._authorize(context, self.probe_auth)
        try:
            as_of = date.fromisoformat(request.as_of)
        except ValueError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid archive date")
        try:
            open_history(as_of)
        except (HistoryUnavailable, OSError, sqlite3.Error):
            return pb.ArchiveStatus(available=False)
        return pb.ArchiveStatus(available=True)

    def ReferenceCapacity(self, request, context):
        self._authorize(context, self.probe_auth)
        try:
            cutoff = date.fromisoformat(request.as_of)
            if request.dataset != DATASET or not HISTORY_START <= cutoff <= datetime.now(UTC).date():
                raise ValueError
        except ValueError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "unknown reference or invalid cutoff")
        try:
            state, reference = self.references.lookup(cutoff)
        except (ValueError, OSError, sqlite3.Error):
            context.abort(grpc.StatusCode.UNAVAILABLE, "reference archive unavailable")
        if state == "pending":
            context.abort(grpc.StatusCode.UNAVAILABLE, "market_data_recovery_pending")
        if state != "available":
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "reference_" + state)
        return pb.ReferenceCapacityResult(dataset=DATASET, as_of=request.as_of, editions=[
            pb.CapacityEdition(edition_date=row["edition"], bcf_per_year=row["value"], source_url=row["source_url"],
                               source_table=row["table"], sha256=row["raw_sha256"], available_from=row["available_from"],
                               availability_evidence_url=row["availability_evidence_url"] or "")
            for row in reference["observations"]])

    def EquityCloseMove(self, request, context):
        self._authorize(context, self.probe_auth)
        try:
            day, cutoff = date.fromisoformat(request.day), date.fromisoformat(request.as_of)
            if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,23}", request.ticker) or not HISTORY_START < day <= cutoff:
                raise ValueError
        except ValueError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid equity or observation date")
        try:
            series = read_series(open_history(cutoff), f"moex.close.{request.ticker}",
                                 max(HISTORY_START, day - timedelta(days=14)), cutoff, day)
        except NoDataAsOf:
            self._recover_closes(request.ticker, day, cutoff, context)
        except (HistoryUnavailable, OSError):
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "equity closes unavailable at cutoff")
        except sqlite3.Error:
            context.abort(grpc.StatusCode.UNAVAILABLE, "market recovery store unavailable")
        rows = sorted(series["observations"], key=lambda row: row["date"])
        # The MOEX archive labels its currency RUB; an equity close is per share.
        if (series["unit"] not in ("RUB", "RUB/share") or series["params"].get("kind") != "share"
                or series["params"].get("ticker") != request.ticker):
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "unexpected equity series metadata")
        if len(rows) < 2 or rows[-1]["date"] != request.day:
            self._recover_closes(request.ticker, day, cutoff, context)
        if rows[-2]["date"] >= request.day or any(not isfinite(row["value"]) or row["value"] <= 0 for row in rows[-2:]):
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "two distinct positive closes required")
        return pb.EquityCloseMoveResult(previous_day=rows[-2]["date"],
                                        previous_close=rows[-2]["value"], close=rows[-1]["value"])

    @staticmethod
    def _recover_closes(ticker, day, cutoff, context):
        path = configured_path()
        if path is not None:
            try:
                source_url(ticker)
                state = Store(path).enqueue(ticker, day, cutoff)
            except ValueError:
                state = 'unsupported'
            except sqlite3.Error:
                context.abort(grpc.StatusCode.UNAVAILABLE, "market recovery store unavailable")
            # Publication may have committed between the archive read and enqueue.
            if state in ('search', 'verify', 'published'):
                context.abort(grpc.StatusCode.UNAVAILABLE, "market_data_recovery_pending")
            if state == 'failed':
                context.abort(grpc.StatusCode.UNAVAILABLE, "market_data_recovery_failed")
        context.abort(grpc.StatusCode.FAILED_PRECONDITION, "two verified equity closes unavailable at cutoff")

    def PrepareSnapshot(self, request, context):
        self._authorize(context, self.snapshot_auth)
        return self._snapshot(request, context)

    def CheckCoverage(self, request, context):
        self._authorize(context, self.probe_auth)
        if any(len(binding.lags) > 16 for binding in request.bindings.values()):
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "too many coverage lags")
        result = self._snapshot(request, context)
        response = pb.CoverageResult(snapshot_sha256=hashlib.sha256(result.snapshot_json).digest(),
                                     baselines=result.baselines)
        if any(binding.lags for binding in request.bindings.values()):
            series = json.loads(result.snapshot_json)["series"]
            start = date.fromisoformat(request.simulation_start)
            for alias, binding in request.bindings.items():
                days = {(start - timedelta(days=lag)).isoformat() for lag in binding.lags}
                if days:
                    item = series[alias]
                    for row in item["rows"]:
                        if row["day"] in days:
                            response.exact_lagged_observations[alias].rows.add(day=row["day"], value=row["value"],
                                source=item["source"], dataset=item["dataset"])
        return response

    def _snapshot(self, request, context):
        if request.ByteSize() > 256 * 1024 or len(request.bindings) > 128 or len(request.baselines) > 128:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "snapshot request exceeds limits")

        def bindings(items):
            return {key: Binding(item.dataset, item.unit, tuple(item.lags), item.carry_latest_hormuz)
                    for key, item in sorted(items.items())}

        try:
            snapshot, baselines = prepare_engine_inputs(
                bindings(request.bindings), bindings(request.baselines),
                history_start=date.fromisoformat(request.history_start),
                simulation_start=date.fromisoformat(request.simulation_start),
                observation_as_of=date.fromisoformat(request.observation_as_of) if request.observation_as_of else None,
            )
        except (OSError, sqlite3.Error):
            LOG.warning("Market Data archive I/O failed")
            context.abort(grpc.StatusCode.UNAVAILABLE, "market archive temporarily unreadable")
        except (SnapshotUnavailable, HistoryUnavailable) as exc:
            LOG.warning("Market Data snapshot unavailable: %s", exc)
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "market history does not cover the requested inputs")
        except (ValueError, KeyError, OverflowError):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid snapshot bindings or dates")
        response = pb.SnapshotResult(snapshot_json=snapshot)
        for name, value in baselines.items():
            response.baselines[name].CopyFrom(pb.Baseline(day=value["day"], value=value["value"],
                dataset=value["dataset"], source=value["source"]))
        if len(snapshot) > MAX_SNAPSHOT or response.ByteSize() > RPC_LIMIT:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "snapshot exceeds RPC limits")
        return response


def create_server(snapshot_token, probe_token):
    server = grpc.server(ThreadPoolExecutor(max_workers=4), maximum_concurrent_rpcs=4,
                         options=(("grpc.max_send_message_length", RPC_LIMIT),))
    rpc.add_MarketDataServicer_to_server(MarketData(snapshot_token, probe_token), server)
    return server


def main():
    server = create_server(os.environ["MARKET_DATA_SNAPSHOT_TOKEN"], os.environ["MARKET_DATA_PROBE_TOKEN"])
    server.add_insecure_port("0.0.0.0:50057")
    server.start()
    server.wait_for_termination()


if __name__ == "__main__":
    main()
