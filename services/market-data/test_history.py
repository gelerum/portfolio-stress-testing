import json
import os
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from alfred_data import load_alfred_history
from api import check_coverage, get_market_data
from catalog import CATALOG
from history import HISTORY_START, refresh_history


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

    @staticmethod
    def load(series_id, spec, start, end):
        available = max(DAY, spec.get("published_at", DAY))
        return [(DAY, 20.0 if spec["params"].get("edition") == "feb22" else 10.0, available)]

    def test_explicit_refresh_and_offline_point_in_time_reads(self):
        refresh_history(self.path, through=THROUGH)
        self.assertEqual(set(json.loads(self.path.read_text())["series"]), set(CATALOG))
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
