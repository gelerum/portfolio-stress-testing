import unittest

from scenario_discovery.input_files.portfolio import process_portfolio


class PortfolioProcessingTests(unittest.TestCase):
    def snapshot(self):
        return {
            "portfolio_snapshot_id": "test", "as_of": "2026-11-28T00:00:00Z",
            "valuation_currency": "RUB", "total_positions_value": "100",
            "positions": [
                {"instrument_uid": "a", "ticker": "A", "name": "A", "instrument_type": "share",
                 "quantity_unit": "security", "quantity": "2", "position_value_in_valuation_currency": "75"},
                {"instrument_uid": "b", "ticker": "B", "name": "B", "instrument_type": "bond",
                 "quantity_unit": "security", "quantity": "1", "position_value_in_valuation_currency": "25"},
            ],
        }

    def test_weights_and_invalid_financial_input(self):
        self.assertEqual(process_portfolio(self.snapshot())["positions"][0]["weight"], "0.75")
        for field, value in [("total_positions_value", "99"), ("total_positions_value", "NaN")]:
            data = self.snapshot()
            data[field] = value
            with self.assertRaises(ValueError):
                process_portfolio(data)
        data = self.snapshot()
        data["positions"][1]["instrument_uid"] = "a"
        with self.assertRaises(ValueError):
            process_portfolio(data)
