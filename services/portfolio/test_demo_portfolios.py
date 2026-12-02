import json
from decimal import Decimal
from unittest import TestCase

from demo_portfolios import WEIGHTS, make_portfolios
from portfolio_snapshot import parse_portfolio


class DemoPortfolioTests(TestCase):
    def setUp(self):
        self.as_of = "2026-02-21T00:00:00+00:00"
        self.marks = {
            ticker: {"close_rub": "123.43", "instrument_uid": ticker,
                     "available_at": self.as_of, "source": "fixture:demo-marks"}
            for weights in WEIGHTS.values() for ticker in weights
        }

    def test_sizes_and_rebalance_at_same_notional(self):
        output = make_portfolios(self.marks, self.as_of)
        self.assertEqual(output, make_portfolios(self.marks, self.as_of))
        for key, raw in output.items():
            parse_portfolio(raw)
            document = json.loads(raw)
            self.assertTrue(document["synthetic_holdings"])
            self.assertEqual(Decimal(document["total_positions_value"]), Decimal(1_000_000))
            self.assertEqual({row["ticker"]: Decimal(row["position_value_in_valuation_currency"]) / 10000
                              for row in document["positions"]}, WEIGHTS[key])
        self.assertEqual(WEIGHTS["oil"]["LKOH"] - WEIGHTS["oil-rebalanced"]["LKOH"],
                         WEIGHTS["oil-rebalanced"]["SBMM"])

    def test_revised_mark_changes_only_affected_snapshot_ids(self):
        first = make_portfolios(self.marks, self.as_of)
        self.marks["SBMM"]["close_rub"] = "123.44"
        second = make_portfolios(self.marks, self.as_of)
        self.assertEqual(first["oil"], second["oil"])
        self.assertNotEqual(parse_portfolio(first["oil-rebalanced"])[0], parse_portfolio(second["oil-rebalanced"])[0])

    def test_missing_and_future_marks_are_not_invented(self):
        self.marks["SBMM"]["available_at"] = "2026-02-22T00:00:00+00:00"
        with self.assertRaisesRegex(ValueError, "SBMM.*not yet available"):
            make_portfolios(self.marks, self.as_of)
        del self.marks["SBMM"]
        with self.assertRaisesRegex(ValueError, "missing RUB marks: SBMM"):
            make_portfolios(self.marks, self.as_of)
