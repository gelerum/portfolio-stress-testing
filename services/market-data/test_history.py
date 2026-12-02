import hashlib
import json
import os
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from alfred_data import load_alfred_history
from api import check_coverage, get_market_data
from catalog import CATALOG, CBR_RATE_SERIES, ISSUER_CREDIT_ARCHIVE
from engine_snapshot import (
    Binding,
    SnapshotUnavailable,
    build_engine_snapshot,
    prepare_engine_inputs,
)
from history import HISTORY_START, HistoryUnavailable, open_history, refresh_history

BRENT = "fred.brent_spot"
STEO = "eia.steo.world_supply"
HORMUZ = "eia.hormuz_oil_flow"
DAY = date(2022, 1, 1)
THROUGH = date(2025, 6, 30)


class MarketDataHistoryTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.path = Path(root) / "data" / "history.json"
        self.enterContext(patch.dict(os.environ, {"MARKET_DATA_HISTORY_PATH": str(self.path),
                                                  "FRED_API_KEY": "fake"}))
        releases = [
            {"published_at": date(2022, 2, 8), "source_url": "https://example.test/feb", "edition": "feb22"},
            {"published_at": date(2021, 12, 7), "source_url": "https://example.test/dec", "edition": "dec21"},
        ]
        rows = [
            (DAY, 12.0, date(2022, 1, 2), date(2022, 1, 4)),
            (DAY, 15.0, date(2022, 1, 5), date(2022, 1, 5)),
            (DAY, None, date(2022, 1, 6), THROUGH),
        ]
        self.list_releases = self.enterContext(patch("history.list_steo_releases", return_value=releases))
        self.alfred = self.enterContext(patch("history.load_alfred_history", return_value=rows))
        self.observations = self.enterContext(patch("history.load_observations", side_effect=self.load))
        self.rates = self.enterContext(patch("history.load_cbr_rate_observations", return_value={
            series_id: [(date(2022, 1, 10), 8.5, date(2022, 1, 11 if series_id == "cbr.ruonia" else 10))]
            for series_id in CBR_RATE_SERIES
        }))

    @staticmethod
    def load(series_id, spec, start, end):
        available = max(DAY, spec.get("published_at", DAY))
        return [(DAY, 20.0 if spec["params"].get("edition") == "feb22" else 10.0, available)]

    def test_provider_refresh_does_not_replace_operator_issuer_credit_archive(self):
        self.path.parent.mkdir()
        raw = json.dumps({"series": {next(iter(ISSUER_CREDIT_ARCHIVE)): []}})
        self.path.write_text(raw)
        with self.assertRaisesRegex(ValueError, "Импортированный кредитный архив"):
            refresh_history(self.path, through=THROUGH)
        self.assertEqual(self.path.read_text(), raw)
        self.list_releases.assert_not_called()

    def test_pinned_history_rejects_modified_file(self):
        refresh_history(self.path, through=THROUGH)
        raw = self.path.read_bytes()
        with patch.dict(os.environ, {"MARKET_DATA_HISTORY_SHA256": hashlib.sha256(raw).hexdigest()}):
            self.assertTrue(open_history(THROUGH)["series"])
            self.path.write_bytes(raw.replace(b"12.0", b"13.0", 1))
            with self.assertRaises(HistoryUnavailable):
                open_history(THROUGH)

    def test_explicit_refresh_and_offline_point_in_time_reads(self):
        refresh_history(self.path, through=THROUGH)
        self.assertEqual(set(json.loads(self.path.read_text())["series"]), CATALOG.keys() - ISSUER_CREDIT_ARCHIVE.keys())
        self.alfred.assert_called_once_with("DCOILBRENTEU", HISTORY_START, THROUGH, api_key="fake")
        self.assertTrue(all(call.args[2:] == (HISTORY_START, THROUGH) for call in self.observations.call_args_list))
        for provider in (self.list_releases, self.alfred, self.observations):
            provider.reset_mock(side_effect=True)
            provider.side_effect = AssertionError("network used from a snapshot request")
        first = get_market_data([BRENT, STEO], "2022-01-01", "2022-01-04")["series"]
        first[BRENT]["observations"][0]["value"] = 999.0
        old = get_market_data([BRENT, STEO], "2022-01-01", "2022-01-04")["series"]
        revised = get_market_data([BRENT, STEO], "2022-01-01", "2022-01-05")["series"]
        self.assertEqual(old[BRENT]["observations"][0]["value"], 12.0)
        self.assertEqual(revised[BRENT]["observations"][0]["value"], 15.0)
        self.assertEqual(old[STEO]["params"]["edition"], "dec21")
        new = get_market_data([STEO], "2022-01-01", "2022-02-08")["series"]
        self.assertEqual(new[STEO]["observations"][0]["value"], 20.0)
        self.assertEqual(get_market_data([BRENT], "2022-01-01", "2022-01-06")["error"]["code"], "no_data_as_of")
        coverage = check_coverage([BRENT, HORMUZ, "unknown"], "2022-01-01", "2022-01-01")["series"]
        self.assertEqual([coverage[k]["status"] for k in coverage],
                         ["no_data_as_of", "not_yet_published", "unknown_series"])
        for provider in (self.list_releases, self.alfred, self.observations):
            provider.assert_not_called()

    def test_rates_only_refresh_offline_cutoff_and_atomic_failure(self):
        refresh_history(self.path, through=THROUGH, rates_only=True)
        before = self.path.read_bytes()
        self.assertEqual(set(json.loads(before)["series"]), set(CBR_RATE_SERIES))
        self.list_releases.assert_not_called()
        self.alfred.assert_not_called()
        self.observations.assert_not_called()
        self.rates.side_effect = RuntimeError("network unavailable")
        query = ["cbr.key_rate", "cbr.ofz_zcyc.10y"]
        self.assertEqual(get_market_data(query, "2022-01-01", "2022-01-09")["error"]["code"], "no_data_as_of")
        series = get_market_data(query, "2022-01-01", "2022-01-10")["series"]
        self.assertEqual(series[query[1]]["observations"], [
            {"date": "2022-01-10", "value": 8.5, "available_at": "2022-01-10"}
        ])
        self.assertEqual(series[query[0]]["unit"], "pct")
        bindings = {"key_rate": Binding(query[0], "pct"), "ofz_10y": Binding(query[1], "pct")}
        with self.assertRaises(SnapshotUnavailable):
            build_engine_snapshot(bindings, history_start=DAY, simulation_start=date(2022, 1, 10))
        snapshot = json.loads(build_engine_snapshot(bindings, history_start=DAY, simulation_start=date(2022, 1, 11)))
        self.assertEqual(snapshot["series"]["ofz_10y"]["rows"][0]["available_at"], "2022-01-11T00:00:00+00:00")
        with self.assertRaises(RuntimeError):
            refresh_history(self.path, through=THROUGH, rates_only=True)
        self.assertEqual(self.path.read_bytes(), before)

    def test_ruonia_enters_engine_only_on_day_after_publication(self):
        refresh_history(self.path, through=THROUGH, rates_only=True)
        bindings = {"ruonia": Binding("cbr.ruonia", "pct")}
        with self.assertRaisesRegex(ValueError, "no_data_as_of"):
            prepare_engine_inputs({}, bindings, history_start=HISTORY_START, simulation_start=date(2022, 1, 11))
        _, latest = prepare_engine_inputs({}, bindings, history_start=HISTORY_START, simulation_start=date(2022, 1, 12))
        self.assertEqual(latest["ruonia"]["day"], "2022-01-10")
        self.assertEqual(latest["ruonia"]["available_at"], "2022-01-12T00:00:00+00:00")

    def test_rates_only_refuses_to_replace_full_archive(self):
        refresh_history(self.path, through=THROUGH)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "отдельный путь"):
            refresh_history(self.path, through=THROUGH, rates_only=True)
        self.assertEqual(self.path.read_bytes(), before)

    def test_missing_stale_and_pre_2022(self):
        self.assertEqual(get_market_data([BRENT], "2021-12-31", "2022-01-05")["error"]["code"], "invalid_request")
        self.assertEqual(get_market_data([BRENT], "2022-01-01", "2022-01-05")["error"]["code"], "history_unavailable")
        self.alfred.assert_not_called()
        refresh_history(self.path, through=THROUGH)
        self.assertEqual(check_coverage([BRENT], "2022-01-01", "2025-07-01")["error"]["code"], "history_unavailable")

    def test_explicit_refresh_replaces_cached_archive_and_failure_keeps_it(self):
        refresh_history(self.path, through=THROUGH)
        query = ([BRENT], "2022-01-01", "2022-01-05")
        original = get_market_data(*query)
        before = self.path.read_bytes()
        self.alfred.side_effect = RuntimeError("provider failed")
        with self.assertRaises(RuntimeError):
            refresh_history(self.path, through=THROUGH)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(get_market_data(*query), original)
        self.alfred.side_effect = None
        self.alfred.return_value = [(DAY, 22.0, DAY, THROUGH)]
        refresh_history(self.path, through=THROUGH)
        self.assertEqual(get_market_data(*query)["series"][BRENT]["observations"][0]["value"], 22.0)


class AlfredHistoryTests(unittest.TestCase):
    def test_downloads_paginated_validity_intervals(self):
        rows = [
            {"date": "2022-01-01", "realtime_start": "2022-01-02", "realtime_end": "2022-01-04", "value": "12.0"},
            {"date": "2022-01-01", "realtime_start": "2022-01-05", "realtime_end": "9999-12-31", "value": "."},
        ]
        responses = [Mock(**{"json.return_value": {"observations": [row], "count": 2}}) for row in rows]
        with patch("alfred_data.requests.Session") as session:
            request = session.return_value.__enter__.return_value.get
            request.side_effect = responses
            result = load_alfred_history("DCOILBRENTEU", DAY, THROUGH, api_key="fake")
        self.assertEqual([row[1] for row in result], [12.0, None])
        self.assertEqual(result[-1][-1], THROUGH)
        self.assertEqual([call.kwargs["params"]["offset"] for call in request.call_args_list], [0, 1])
        self.assertEqual(request.call_args.kwargs["params"]["realtime_start"], "2022-01-01")
