import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from scenario_discovery.scenarios import llm

# Exercise the actual HTTP gateway with a local, deterministic backend.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "llm-gateway"))
from gateway import handler_for
from test_gateway import server


class GatewayEventTests(unittest.TestCase):
    def setUp(self):
        self.context = {"factors": [{"id": "rates", "weight": 0.62, "tickers": ["SBER"]}]}
        self.articles = [{"article_id": key, "factor_ids": ["rates"], "title": title,
                          "text": title, "published_at": "2026-11-29T00:00:00Z"}
                         for key, title in (("a", "Ипотека"), ("b", "Кредитование компаний"))]
        self.first = {"event": "  «динамика   ипотечных выдач».  ", "description": "Связь через спрос на кредиты.",
                      "factor_ids": ["rates"], "source_ids": ["a"], "assumptions": [],
                      "event_context": "Публикация описывает ипотечные выдачи.",
                      "outcomes": [{"title": "Выдачи замедлятся", "portfolio_channel": "Спрос может снизиться."},
                                   {"title": "Выдачи сохранятся", "portfolio_channel": "Спрос может не измениться."}]}
        self.second = {**self.first, "event": "Динамика корпоративного кредитования", "source_ids": ["b"]}

    @staticmethod
    def published(row, title):
        return {**{key: value for key, value in row.items() if key != "event"}, "title": title}

    def published_pair(self, first):
        return [self.published(first, "Динамика ипотечных выдач"),
                self.published(self.second, "Динамика корпоративного кредитования")]

    def test_client_through_team_gateway(self):
        calls = []
        scenarios = [self.first, self.second]

        class Backend:
            def complete(self, payload, *, usage):
                calls.append(payload)
                return {"choices": [{"finish_reason": "stop", "message": {
                    "content": json.dumps({"scenarios": scenarios}, ensure_ascii=False)}}]}

        with self.assertLogs('llm_gateway', 'INFO') as logs:
            with server(handler_for(codex=Backend())) as port, patch.dict(
                    "os.environ", {"DISCOVERY_LLM_BASE_URL": f"http://127.0.0.1:{port}/v1",
                                   "DISCOVERY_LLM_MODEL": "team-test"}):
                self.assertEqual(llm.generate_with_llm(self.context, self.articles), self.published_pair(self.first))
        logged, = logs.records
        self.assertEqual(json.loads(logged.getMessage())["agent"], "scenario-discovery")
        payload, = calls
        self.assertEqual(set(payload), {"model", "messages", "response_format"})
        self.assertEqual(payload["model"], "team-test")
        self.assertEqual(payload["response_format"]["type"], "json_schema")
        fields = payload["response_format"]["json_schema"]["schema"]["properties"]["scenarios"]["items"]["required"]
        self.assertIn("event", fields)
        self.assertNotIn("title", fields)
        self.assertEqual(json.loads(payload["messages"][1]["content"])["articles"], self.articles)

    def test_retry_keeps_valid_event_and_rejects_question(self):
        old_question = {**self.second, "event": "Что будет с портфелем, если кредитование вырастет?"}
        with patch.object(llm, "request_scenarios", side_effect=[[self.first, old_question], [self.second]]) as chat:
            self.assertEqual(llm.generate_with_llm(self.context, self.articles), self.published_pair(self.first))
        task = json.loads(chat.call_args.args[1]["messages"][1]["content"])
        self.assertEqual(task["requested_count"], 1)
        self.assertEqual(task["existing_events"], ["Динамика ипотечных выдач"])

        self.assertEqual(task["articles"], self.articles[1:])

    def test_related_publication_can_be_cited_but_cannot_get_another_card(self):
        related = {**self.articles[0], "article_id": "copy", "source_name": "Another outlet"}
        grouped = [{**self.articles[0], "related_sources": [related]}, self.articles[1]]
        cites_copy = {**self.first, "source_ids": ["copy"]}
        duplicate = {**self.first, "event": "Объём ипотечных выдач"}
        with patch.object(llm, "request_scenarios", side_effect=[[cites_copy, duplicate], [self.second]]) as chat:
            self.assertEqual(llm.generate_with_llm(self.context, grouped), self.published_pair(cites_copy))
        task = json.loads(chat.call_args.args[1]["messages"][1]["content"])
        self.assertEqual(task["articles"], self.articles[1:])

    def test_filter_after_one_event_preserves_it(self):
        with patch.object(llm, "request_scenarios", side_effect=[[self.first], llm.GenerationDeclined()]):
            self.assertEqual(llm.generate_with_llm(self.context, self.articles), self.published_pair(self.first)[:1])

    def test_live_event_requires_alternative_outcomes(self):
        for outcomes in ([], self.first["outcomes"][:1], self.first["outcomes"][:1] * 2):
            with self.subTest(outcomes=outcomes), self.assertRaises(ValueError):
                llm.prepare_scenario({**self.first, "outcomes": outcomes}, self.context, self.articles)
