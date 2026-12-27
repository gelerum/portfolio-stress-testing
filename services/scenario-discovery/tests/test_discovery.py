import json
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from scenario_discovery.input_files.news_client import DEFAULT_NEWS, load_news
from scenario_discovery.input_files.portfolio_file import load_portfolio
from scenario_discovery.input_files.validation import timestamp
from scenario_discovery.scenarios.discovery import discover
from scenario_discovery.scenarios.llm import validate_scenarios

ROOT = Path(__file__).resolve().parents[1]


class DiscoveryTests(unittest.TestCase):
    def data(self, portfolio_name="oil_portfolio.xlsx"):
        portfolio = load_portfolio(ROOT / "examples/portfolios" / portfolio_name)
        return {
            "portfolio": portfolio,
            "news_pack": load_news(DEFAULT_NEWS, timestamp(portfolio["as_of"])),
            "mode": "demo",
        }

    def test_end_to_end_and_portfolio_personalization(self):
        result = discover(self.data())
        self.assertEqual(len(result["scenarios"]), 2)
        bond = next(f for f in result["context"]["factors"] if f["id"] == "bond_rates")
        self.assertEqual(bond["tickers"], ["DEMO_BOND"])
        self.assertAlmostEqual(result["context"]["coverage"], 2 / 3 + bond["weight"])
        self.assertEqual(result["scenarios"][0]["factor_ids"], ["oil"])
        self.assertEqual(result["portfolio"]["total_positions_value"], "150000")
        result = discover(self.data("banking_portfolio.xlsx"))
        self.assertEqual(result["portfolio"]["total_positions_value"], "150000")
        self.assertEqual(result["scenarios"][0]["factor_ids"], ["rates"])

    def test_empty_retrieval_and_custom_hypothesis(self):
        data = self.data()
        data["news_pack"] = {"articles": [], "rejected": []}
        self.assertEqual(discover(data)["scenarios"], [])
        data = {"mode": "llm", "custom_text": "  Нефть падает на 25%\nна два месяца.  "}
        with patch("scenario_discovery.scenarios.discovery.generate_with_llm") as model:
            proposal = discover(data)["scenarios"][0]
            model.assert_not_called()
        self.assertEqual(proposal["title"], data["custom_text"])
        self.assertEqual(proposal["origin"], "user")
        self.assertEqual(proposal["source_ids"], [])
        self.assertEqual(proposal["description"], data["custom_text"])

    def test_generation_timing_logs_counts_and_failures(self):
        data = self.data()
        data["mode"] = "llm"
        logger = "scenario_discovery.scenarios.discovery"
        with (patch(f"{logger}.generate_with_llm", return_value=[]),
              self.assertLogs(logger, level="INFO") as logs):
            self.assertEqual(discover(data)["scenarios"], [])
        self.assertRegex(logs.output[0], r"candidates=\d+ cards=0 duration=\d+\.\d+s")
        with (patch(f"{logger}.generate_with_llm", side_effect=ValueError("private source text")),
              self.assertLogs(logger, level="INFO") as logs,
              self.assertRaises(ValueError)):
            discover(data)
        self.assertIn("result=ValueError", logs.output[0])
        self.assertNotIn("private source text", logs.output[0])

    def test_multi_factor_article_keeps_second_topic_and_output_has_no_urls(self):
        data = self.data()
        oil = next(article for article in data["news_pack"]["articles"] if "нефти" in article["title"])
        oil["text"] += " Обсуждались и процентные ставки."
        result = discover(data)
        self.assertEqual([scenario["factor_ids"] for scenario in result["scenarios"]], [["oil"], ["rates"]])
        self.assertNotIn("https://", json.dumps(result, ensure_ascii=False))
        self.assertTrue(result["scenarios"][0]["source_ids"])

    def test_llm_output_rejects_links_and_excess_scenarios(self):
        result = discover(self.data())
        scenario = deepcopy(result["scenarios"][0])
        with self.assertRaisesRegex(ValueError, "количество"):
            validate_scenarios([scenario] * 3, result["context"], result["articles"])
        scenario["assumptions"] = ["См. https://example.com"]
        with self.assertRaisesRegex(ValueError, "веб-ссылку"):
            validate_scenarios([scenario], result["context"], result["articles"])

    def test_sector_news_follow_holdings(self):
        data = self.data()
        position = deepcopy(data["portfolio"]["positions"][0])
        position["instrument_type"] = "share"
        position["position_value_in_valuation_currency"] = data["portfolio"]["total_positions_value"]
        data["portfolio"]["positions"] = [position]
        headlines = {"fuel": "Россия планирует нарастить импорт топлива",
                     "mortgage": "Замедлилась выдача ипотеки",
                     "ads": "Рекламные бюджеты в интернете выросли",
                     "gas": "Газовые хранилища Германии заполнены наполовину"}
        base = data["news_pack"]["articles"][0]
        data["news_pack"]["articles"] = [
            {**base, "article_id": key, "title": title, "text": title + ". Сделки оценили в миллиарды рублей."}
            for key, title in headlines.items()
        ]
        for ticker, story in (("SBER", "mortgage"), ("LKOH", "fuel"), ("YDEX", "ads"), ("GAZP", "gas")):
            with self.subTest(ticker=ticker):
                position["ticker"] = ticker
                result = discover(data)
                self.assertEqual([a["article_id"] for a in result["articles"]], [story])
                self.assertEqual(result["scenarios"][0]["affected_tickers"], [ticker])

    def test_generated_question_must_match_its_own_source(self):
        result = discover(self.data())
        oil, rates = result["scenarios"]
        mortgage = {**oil, "title": "Что будет с портфелем, если выдача ипотеки замедлится?"}
        wrong_source = {**rates, "source_ids": oil["source_ids"]}
        for invalid in (mortgage, wrong_source):
            self.assertEqual(validate_scenarios([invalid, rates], result["context"], result["articles"]), [rates])

    def test_unknown_sources_rejected_and_no_silent_llm_fallback(self):
        result = discover(self.data())
        scenarios = deepcopy(result["scenarios"])
        scenarios[0]["source_ids"] = ["invented"]
        with self.assertRaises(ValueError):
            validate_scenarios(scenarios, result["context"], result["articles"])
        data = self.data()
        data["mode"] = "llm"
        with (patch("scenario_discovery.scenarios.llm.urlopen", side_effect=TimeoutError),
              self.assertRaisesRegex(ValueError, "LLM недоступна")):
            discover(data)
