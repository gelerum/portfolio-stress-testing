import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from scenario_discovery.scenarios import retrieval


class RetrievalTests(unittest.TestCase):
    def test_neighbors_reranked_and_merged_across_factors(self):
        as_of = datetime(2026, 11, 29, tzinfo=UTC)
        def row(key, title):
            return {"article_id": key, "title": title, "text": title, "published_at": as_of, "source_name": "demo"}
        strait = row("s", "Ограничение судоходства в Ормузском проливе")
        credit = row("c", "Замедление ипотеки")
        sport = row("x", "Спортивные итоги")
        factors = [{"id": "oil", "name": "Нефть", "weight": 0.70, "tickers": ["LKOH"]},
                   {"id": "rates", "name": "Ставки", "weight": 0.30, "tickers": ["SBER"]}]
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = {"embedding_config_id": "cfg"}
        db.execute.return_value.fetchall.side_effect = [[sport, strait], [credit, strait]]
        encoded = {"role": "query", "normalized": True, "model": "qwen", "revision": "pinned",
                   "embeddings": [[1.0] + [0.0] * 1023] * 2}
        with (patch.object(retrieval.psycopg, "connect") as connect,
              patch.object(retrieval, "post_json", side_effect=[encoded, {"scores": [-1, 3]}, {"scores": [3, 1]}]) as post):
            connect.return_value.__enter__.return_value = db
            result = retrieval.ranked_news({"factors": factors}, as_of)
        self.assertEqual([r["article_id"] for r in result], ["s", "c"])
        self.assertEqual(result[0]["factor_ids"], ["oil", "rates"])
        sql, params = db.execute.call_args.args
        self.assertIn("<=>", sql)
        self.assertEqual(params["since"], as_of - timedelta(days=14))
        self.assertEqual(post.call_args_list[0].args[1]["role"], "query")
        self.assertEqual(post.call_args.args[1]["documents"][0], credit["title"] + "\n" + credit["text"])

    def test_no_known_factors_and_malformed_embeddings(self):
        with patch.object(retrieval, "post_json", return_value={}) as post:
            self.assertEqual(retrieval.ranked_news({"factors": []}, datetime.now(UTC)), [])
            post.assert_not_called()
            with self.assertRaisesRegex(ValueError, "векторы"):
                retrieval.ranked_news({"factors": [{"name": "Газ", "tickers": ["GAZP"]}]}, datetime.now(UTC))
