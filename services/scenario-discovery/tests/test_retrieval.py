import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

from scenario_discovery.scenarios import retrieval


class RetrievalTests(unittest.TestCase):
    def test_neighbors_reranked_and_merged_across_factors(self):
        as_of = datetime(2026, 11, 29, tzinfo=UTC)

        def row(key, title):
            return SimpleNamespace(article_id=key, title=title, text=title,
                                   published_at=as_of.isoformat(), source_name="demo")

        strait = row("s", "Ограничение судоходства в Ормузском проливе")
        credit = row("c", "Замедление ипотеки")
        sport = row("x", "Спортивные итоги")
        factors = [{"id": "oil", "name": "Нефть", "weight": 0.70, "tickers": ["LKOH"]},
                   {"id": "rates", "name": "Ставки", "weight": 0.30, "tickers": ["SBER"]}]
        response = SimpleNamespace(batches=[SimpleNamespace(publications=[sport, strait]),
                                            SimpleNamespace(publications=[credit, strait])])
        with (patch.object(retrieval, "_news_call", return_value=response) as call,
              patch.object(retrieval, "post_json", side_effect=[{"scores": [-1, 3]}, {"scores": [3, 1]}]) as post):
            result = retrieval.ranked_news({"factors": factors}, as_of)
        self.assertEqual([r["article_id"] for r in result], ["s", "c"])
        self.assertEqual(result[0]["factor_ids"], ["oil", "rates"])
        method, make_request, _ = call.call_args.args
        self.assertEqual(method, "Search")
        request = make_request(SimpleNamespace(SearchRequest=SimpleNamespace))
        self.assertEqual(request.as_of, as_of.isoformat())
        self.assertEqual(len(request.queries), 2)
        self.assertEqual(post.call_args.args[1]["documents"][0], credit.title + "\n" + credit.text)

    def test_no_known_factors_and_mismatched_response(self):
        with patch.object(retrieval, "_news_call", return_value=SimpleNamespace(batches=[])) as call:
            self.assertEqual(retrieval.ranked_news({"factors": []}, datetime.now(UTC)), [])
            call.assert_not_called()
            with self.assertRaisesRegex(retrieval.RetrievalUnavailable, "число пакетов"):
                retrieval.ranked_news({"factors": [{"name": "Газ", "tickers": ["GAZP"]}]}, datetime.now(UTC))
