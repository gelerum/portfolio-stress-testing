import json
import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from threading import Thread
from urllib.request import urlopen
from unittest.mock import Mock, patch

import grpc

SERVICES = Path(__file__).resolve().parents[2]
sys.path.append(str(SERVICES.parent / "proto"))
spec = spec_from_file_location("api_gateway_under_test", SERVICES / "api-gateway/gateway.py")
gateway = module_from_spec(spec)
spec.loader.exec_module(gateway)
from scenario_discovery.server import create_server, pb, rpc
from scenario_discovery.scenarios.llm import QUESTION

news_pb, news_rpc = grpc.protos_and_services("news_parser/v1/news.proto")
NEWS_TOKEN = "n" * 32
DISCOVERY_TOKEN = "d" * 32


class FakeNews(news_rpc.NewsParserServicer):
    def Search(self, request, context):
        if dict(context.invocation_metadata()).get("authorization") != f"Bearer {NEWS_TOKEN}":
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "wrong token")
        return news_pb.SearchResponse(batches=[news_pb.Matches(publications=[news_pb.Publication(
            article_id="p1", title="Экспорт нефти", text="Обзор поставок нефти", source_name="fixture",
            published_at=datetime.now(UTC).isoformat())]) for _ in request.queries])

    def SelectMarkets(self, request, context):
        return news_pb.SelectMarketsResponse(markets=[news_pb.Market(id="m1", question="Will a treaty be signed by 2030?")])


class RpcTests(unittest.TestCase):
    def test_gateway_to_discovery_to_news_with_normalization(self):
        news_server = grpc.server(ThreadPoolExecutor(max_workers=1))
        news_rpc.add_NewsParserServicer_to_server(FakeNews(), news_server)
        discovery_server = create_server(DISCOVERY_TOKEN)
        for server in (news_server, discovery_server):
            port = server.add_insecure_port("127.0.0.1:0")
            server.start()
            self.addCleanup(lambda server=server: server.stop(0).wait())
            if server is news_server:
                news_port = port

        def generate(_url, payload):
            task = json.loads(payload["messages"][1]["content"])
            if task["existing_events"]:
                return []
            return [{"title": QUESTION + "экспорт нефти сократится?", "description": "Меньший объём экспортных поставок.",
                     "factor_ids": task["articles"][0]["factor_ids"], "source_ids": ["p1"],
                     "assumptions": ["Спрос не изменится."],
                     "event_context": "Источник описывает возможное снижение экспорта.",
                     "outcomes": [{"title": "Поставки сократятся", "portfolio_channel": "Изменится предложение нефти."},
                                  {"title": "Поставки сохранятся", "portfolio_channel": "Фактор предложения не меняется."}]}]

        with (patch.dict(os.environ, {"NEWS_PARSER_RPC_TARGET": f"127.0.0.1:{news_port}",
                                      "NEWS_PARSER_RPC_TOKEN": NEWS_TOKEN}),
              patch("scenario_discovery.scenarios.retrieval.post_json", return_value={"scores": [2.0]}),
              patch("scenario_discovery.scenarios.llm.request_scenarios", side_effect=generate),
              patch("scenario_discovery.scenarios.global_events.request_scenarios",
                    return_value=[{"id": "m1", "translation": "Подписание договора к 2030 году"}]),
              grpc.insecure_channel(f"127.0.0.1:{port}") as channel):
            stub = rpc.ScenarioDiscoveryStub(channel)
            with self.assertRaises(grpc.RpcError) as denied:
                stub.Recommend(pb.RecommendRequest(), timeout=3)
            self.assertEqual(denied.exception.code(), grpc.StatusCode.PERMISSION_DENIED)
            with self.assertRaises(grpc.RpcError) as invalid:
                stub.Recommend(pb.RecommendRequest(), timeout=3,
                               metadata=(("authorization", f"Bearer {DISCOVERY_TOKEN}"),))
            self.assertEqual(invalid.exception.code(), grpc.StatusCode.INVALID_ARGUMENT)
            portfolio = SERVICES / "scenario-discovery/examples/portfolio.json"
            client = gateway.DiscoveryClient(channel, DISCOVERY_TOKEN, portfolio)
            agent = Mock()
            agent.supported.return_value = {"stored": {
                "id": "stored", "kind": "portfolio", "title": "Сохранённая гипотеза", "reason": "Pinned",
                "endDate": "2026-12-10", "available": True, "sourceIds": ["old"], "vetted": True}}
            integrated = gateway.DiscoveryClient(channel, DISCOVERY_TOKEN, portfolio, agent)
            ranked = integrated.catalog()["candidates"]
            self.assertEqual(len(ranked), 2)
            self.assertTrue(all(item["available"] and item["planningRequired"] for item in ranked))
            self.assertTrue(all(item["id"].startswith("rec-") for item in ranked))
            agent.supported.assert_not_called()
            with patch.object(integrated.stub, "Recommend", side_effect=grpc.RpcError):
                outage = integrated.catalog()
            self.assertEqual(outage["portfolioSnapshotId"], "example-oil-portfolio")
            self.assertTrue(outage["recommendationsUnavailable"])
            self.assertEqual(outage["candidates"], [])
            with ThreadingHTTPServer(("127.0.0.1", 0), gateway.handler_for(None, None, client)) as http:
                worker = Thread(target=http.serve_forever)
                worker.start()
                try:
                    with urlopen(f"http://127.0.0.1:{http.server_port}/api/v1/scenarios", timeout=6) as result:
                        catalog = json.load(result)
                finally:
                    http.shutdown()
                    worker.join()
        self.assertEqual(catalog["mode"], "recommendations")
        self.assertEqual(catalog["portfolioSnapshotId"], "example-oil-portfolio")
        self.assertEqual(catalog["candidates"][0]["sourceIds"], ["p1"])
        self.assertTrue(catalog["candidates"][0]["assumptions"])
        self.assertFalse(catalog["candidates"][0]["available"])
        self.assertEqual(len(catalog["candidates"][0]["outcomes"]), 2)
        self.assertTrue(catalog["candidates"][0]["eventContext"])
        self.assertEqual(len(catalog["candidates"]), 2)
        self.assertTrue(all(not item["available"] for item in catalog["candidates"]))
        self.assertEqual([(item["kind"], item["title"], item["available"]) for item in catalog["candidates"][:2]],
                         [("portfolio", "Экспорт нефти сократится", False),
                          ("global", "Подписание договора к 2030 году", False)])
