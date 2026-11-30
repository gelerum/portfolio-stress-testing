import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from scenario_discovery.scenarios import llm

# Exercise the actual HTTP gateway with a local, deterministic backend.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "llm-gateway"))
from test_gateway import server
from gateway import handler_for


class GatewayEventTests(unittest.TestCase):
    def setUp(self):
        self.context = {"factors": [{"id": "rates", "weight": 0.62, "tickers": ["SBER"]}]}
        self.articles = [{"article_id": key, "factor_ids": ["rates"], "title": title,
                          "text": title, "published_at": "2026-11-29T00:00:00Z"}
                         for key, title in (("a", "Ипотека"), ("b", "Кредитование компаний"))]
        self.first = {"title": "Что будет с портфелем, если выдача ипотеки замедлится?", "description": "Снижение спроса на кредиты",
                      "factor_ids": ["rates"], "source_ids": ["a"], "assumptions": []}
        self.second = {**self.first, "title": "Что будет с портфелем, если корпоративное кредитование вырастет?", "source_ids": ["b"]}

    def test_client_through_team_gateway(self):
        calls = []
        scenarios = [self.first, self.second]

        class Backend:
            def complete(self, payload):
                calls.append(payload)
                return {"choices": [{"finish_reason": "stop", "message": {
                    "content": json.dumps({"scenarios": scenarios}, ensure_ascii=False)}}]}

        with server(handler_for(codex=Backend())) as port, patch.dict(
                "os.environ", {"DISCOVERY_LLM_BASE_URL": f"http://127.0.0.1:{port}/v1",
                               "DISCOVERY_LLM_MODEL": "team-test"}):
            self.assertEqual(llm.generate_with_llm(self.context, self.articles), scenarios)
        payload, = calls
        self.assertEqual(set(payload), {"model", "messages", "response_format"})
        self.assertEqual(payload["model"], "team-test")
        self.assertEqual(payload["response_format"]["type"], "json_schema")
        self.assertEqual(json.loads(payload["messages"][1]["content"])["articles"], self.articles)

    def test_retry_keeps_valid_event_and_rejects_question(self):
        old_question = {**self.second, "title": "Финансирование модернизации ЖКХ"}
        with patch.object(llm, "request_scenarios", side_effect=[[self.first, old_question], [self.second]]) as chat:
            self.assertEqual(llm.generate_with_llm(self.context, self.articles), [self.first, self.second])
        task = json.loads(chat.call_args.args[1]["messages"][1]["content"])
        self.assertEqual(task["requested_count"], 1)
        self.assertEqual(task["existing_events"], [self.first["title"]])
        self.assertEqual(task["articles"], self.articles[1:])

    def test_gigachat_binds_each_title_to_the_selected_article(self):
        batches = [llm.InvalidModelResponse(), [{"title": self.first["title"]}],
                   [{"title": self.second["title"]}]]
        with patch.dict("os.environ", {"DISCOVERY_PROVIDER": "gigachat"}), patch.object(
                llm, "request_scenarios", side_effect=batches):
            events = llm.generate_with_llm(self.context, self.articles)
        self.assertEqual([event["source_ids"] for event in events], [["a"], ["b"]])
        self.assertEqual([event["title"] for event in events], [self.first["title"], self.second["title"]])

    def test_filter_after_one_event_preserves_it(self):
        with patch.object(llm, "request_scenarios", side_effect=[[self.first], llm.GenerationDeclined()]):
            self.assertEqual(llm.generate_with_llm(self.context, self.articles), [self.first])
