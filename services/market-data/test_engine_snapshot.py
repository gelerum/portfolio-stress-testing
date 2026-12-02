import json
from datetime import date
import unittest
from unittest.mock import patch

from engine_snapshot import Binding, SnapshotUnavailable, _training_rows, build_engine_snapshot, prepare_engine_inputs


class EngineSnapshotTests(unittest.TestCase):
    start = date(2026, 2, 27)
    history = date(2022, 1, 1)

    def test_quarterly_carry_is_explicit_and_versioned(self):
        dataset = "eia.hormuz_oil_flow"
        raw = {"provider": "eia_hormuz", "source_url": "https://example.test/flow", "unit": "mb/d",
               "frequency": "quarterly", "published_at": "2025-06-16", "params": {}, "observations": [
                   {"date": "2025-01-01", "available_at": "2025-06-16", "value": 20.0}]}
        with patch("engine_snapshot.get_market_data", return_value={"series": {dataset: raw}}) as get:
            with self.assertRaisesRegex(SnapshotUnavailable, "required observation missing"):
                build_engine_snapshot({"flow": Binding(dataset, "million_bbl/day", (1,))},
                                      history_start=self.history, simulation_start=self.start)
            bindings = {"flow": Binding(dataset, "million_bbl/day", (1,), True)}
            args = dict(history_start=self.history, simulation_start=self.start)
            encoded = build_engine_snapshot(bindings, **args)
            self.assertEqual(encoded, build_engine_snapshot(bindings, **args))
        get.assert_called_with([dataset], "2022-01-01", "2026-02-26")
        result = json.loads(encoded)
        self.assertEqual(result["cutoff"], "2026-02-27T00:00:00+00:00")
        row, = result["series"]["flow"]["rows"]
        self.assertEqual((row["day"], row["available_at"], row["value"]),
                         ("2026-02-26", "2025-06-17T00:00:00+00:00", 20.0))
        self.assertTrue(row["revision"].startswith("carry:"))

    def test_unavailable_archive_is_not_silently_replaced(self):
        with patch("engine_snapshot.get_market_data", return_value={"error": {
            "code": "history_unavailable", "message": "local file absent",
        }}):
            with self.assertRaisesRegex(SnapshotUnavailable, "history_unavailable"):
                build_engine_snapshot({"brent": Binding("fred.brent_spot", "USD/bbl")},
                                      history_start=self.history, simulation_start=self.start)

    def test_latest_moex_value_is_per_security_and_pins_baseline_provenance(self):
        dataset = "moex.close.LKOH"
        obs = {"date": "2026-02-25", "available_at": "2026-02-25", "value": 150.0}
        raw = {"provider": "tinvest", "source_url": "https://example.test/close", "unit": "RUB",
               "frequency": "session", "published_at": None, "params": {}, "observations": [obs]}
        args = dict(history_start=self.history, simulation_start=self.start)
        bindings = {"lkoh": Binding(dataset, "RUB/share")}
        with patch("engine_snapshot.get_market_data", return_value={"series": {dataset: raw}}) as get:
            first, values = prepare_engine_inputs({}, bindings, **args)
            get.assert_called_once_with([dataset], "2022-01-01", "2026-02-26")
            self.assertEqual(values["lkoh"]["value"], 150)
            self.assertEqual(json.loads(first)["series"], {})
            obs["value"] = 155
            second, _ = prepare_engine_inputs({}, bindings, **args)
            self.assertNotEqual(json.loads(first)["version"], json.loads(second)["version"])

    def test_training_ignores_later_vintage_and_aligns_dates(self):
        def row(day, available, value):
            return {"day": day, "available_at": available + "T00:00:00+00:00", "value": value}
        asset = [row("2024-01-10", "2024-01-11", 100), row("2024-01-11", "2024-01-12", 110),
                 row("2024-01-12", "2024-01-13", 121)]
        brent = [row("2024-01-09", "2024-01-10", 80), row("2024-01-10", "2024-01-11", 88),
                 row("2024-01-11", "2024-01-13", 99)]
        left, right = _training_rows(asset, brent, "2024-01-01")
        self.assertEqual([x["day"] for x in left], ["2024-01-11"])
        self.assertEqual([x["day"] for x in right], ["2024-01-11"])
        self.assertAlmostEqual(left[0]["value"], 0.1)
        self.assertAlmostEqual(right[0]["value"], 0.1)
        self.assertEqual(right[0]["available_at"], "2024-01-12T00:00:00+00:00")
