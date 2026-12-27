import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

PARSER_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PARSER_DIR))
from embedder import Embedder
from polymarket import _news_items, global_markets, refresh_markets


def event(id_, title):
    return {"id": id_, "title": title, "markets": [
        {"id": id_, "active": True, "acceptingOrders": True, "endDate": "2099-01-01T00:00:00Z",
         "outcomes": '["Yes","No"]', "question": title + "?"}]}


def test_indexable_items_are_labeled_and_use_stable_market_ids():
    active = event("1", "Ceasefire by 2030")
    expired = event("2", "Military withdrawal")
    expired["markets"][0]["endDate"] = "2000-01-01T00:00:00Z"
    now = datetime.now(UTC)
    [before] = _news_items([active, expired], now)
    active["markets"][0]["question"] = "Will a ceasefire begin?"
    [after] = _news_items([active], now)
    assert before["link"] == after["link"]
    assert before["title"].startswith("Гипотеза рынка Polymarket:")
    assert "не сообщение о произошедшем событии" in after["text"]
    assert before["title"] != after["title"]


@pytest.fixture
def news_db():
    dsn = os.getenv("NEWS_PARSER_TEST_DSN")
    if not dsn:
        pytest.skip("Set NEWS_PARSER_TEST_DSN to a test PostgreSQL with pgvector available")
    schema = "test_news_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute("CREATE EXTENSION IF NOT EXISTS vector")
        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        test_dsn = make_conninfo(dsn, options=f"-c search_path={schema},public")
        try:
            with psycopg.connect(test_dsn) as test_db:
                test_db.execute((PARSER_DIR / "schema.sql").read_text())
                migration = (PARSER_DIR / "polymarket_schema.sql").read_text()
                test_db.execute(migration)
                test_db.execute(migration)  # safe on an existing volume
            yield test_dsn
        finally:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_hybrid_search_includes_unembedded_news_and_uses_visible_revision(news_db):
    from news_rpc import search

    with psycopg.connect(news_db) as db:
        db.execute("""
            INSERT INTO news (article_id, canonical_url, source_name, title, content_version, duplicate_of_id)
            VALUES ('visible', 'https://test/visible', 'test', 'future text', 'new', NULL),
                   ('future', 'https://test/future', 'test', 'Лукойл', 'one', NULL),
                   ('duplicate', 'https://test/copy', 'test', 'Лукойл', 'one', 'visible'),
                   ('outside', 'https://test/old', 'test', 'Лукойл', 'one', NULL)
        """)
        db.execute("""
            INSERT INTO news_revisions (article_id, content_version, title, published_at, recorded_at)
            VALUES ('visible', 'old', 'Лукойл опубликовал отчёт', '2026-01-09', '2026-01-09'),
                   ('visible', 'new', 'Исправление материала', '2026-01-09', '2026-01-11'),
                   ('future', 'one', 'Лукойл', '2026-01-09', '2026-01-11'),
                   ('duplicate', 'one', 'Лукойл', '2026-01-09', '2026-01-09'),
                   ('outside', 'one', 'Лукойл', '2025-12-01', '2025-12-01')
        """)
    encoded = {"model": "absent", "revision": "absent"}
    with patch("news_rpc.embed_queries", return_value=(encoded, [[1.0] + [0.0] * 1023])):
        cutoff = datetime(2026, 1, 10, tzinfo=UTC)
        assert search(news_db, ["Добыча"], cutoff) == [[]]
        batch, = search(news_db, ["Добыча"], cutoff, [["Лукойл"]])
    assert [(r["article_id"], r["title"]) for r in batch] == [("visible", "Лукойл опубликовал отчёт")]


def test_market_feed_rotation_and_incremental_embeddings(news_db):
    events = [event(str(i), title) for i, title in enumerate(
        ["Trade volume", "Election results", "Military withdrawal", "Ceasefire by 2030"])]
    health = {"model": "Qwen/Qwen3-Embedding-0.6B",
              "revision": "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3", "dimensions": 1024}
    embedder = Embedder(news_db, "http://unused")
    with psycopg.connect(news_db, autocommit=True) as db, \
            patch("polymarket.fetch", side_effect=[{"id": "geo"}, events]) as api, \
            patch.object(embedder, "_health", return_value=health), \
            patch.object(embedder, "_embed", side_effect=lambda texts: [[1.0] + [0.0] * 1023 for _ in texts]):
        assert [m["id"] for m in global_markets(news_db)] == ["3", "2"]
        assert global_markets(news_db)[0]["id"] == "1"
        assert api.call_count == 2
        assert embedder.run() == 4
        assert embedder.run() == 0

        db.execute("UPDATE polymarket_sync_state SET finished='epoch'")
        api.side_effect = OSError("offline")
        assert len(global_markets(news_db)) == 2
        events[3]["markets"][0]["question"] = "Ceasefire by 2031?"
        api.side_effect = [{"id": "geo"}, events[-1:]]
        refresh_markets(news_db)
        assert [m["id"] for m in global_markets(news_db)] == ["3"]
        assert db.execute("SELECT count(*), count(*) FILTER (WHERE in_feed) FROM polymarket_events").fetchone() == (4, 1)
        assert db.execute("SELECT count(*) FROM news").fetchone() == (4,)
        assert embedder.run() == 1
        assert embedder.run() == 0
        assert db.execute("""
            SELECT count(*), min(vector_dims(embedding)) FROM news_embeddings
            JOIN news_revisions USING (article_id, content_version)
            WHERE title LIKE 'Гипотеза рынка Polymarket:%'
        """).fetchone() == (5, 1024)

        # Query through the actual News Parser transport against the same indexed revisions.
        sys.path.append(str(PARSER_DIR.parents[1] / "proto"))
        import grpc
        from news_rpc import create_server, pb, rpc

        token = "n" * 32
        server = create_server(news_db, token)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        encoded = {"model": health["model"], "revision": health["revision"]}
        try:
            with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
                stub = rpc.NewsParserStub(channel)
                metadata = (("authorization", f"Bearer {token}"),)
                request = pb.SearchRequest(queries=["Ceasefire"], as_of=datetime.now(UTC).isoformat())
                with pytest.raises(grpc.RpcError) as denied:
                    stub.Search(request, timeout=3)
                assert denied.value.code() == grpc.StatusCode.PERMISSION_DENIED
                with patch("news_rpc.embed_queries", return_value=(encoded, [[1.0] + [0.0] * 1023])):
                    result = stub.Search(request, metadata=metadata, timeout=5)
                    request.lexical_queries.add(terms=["Ceasefire by 2031"])
                    hybrid = stub.Search(request, metadata=metadata, timeout=5)
                    assert hybrid == result  # the lexical hit is already in the vector candidates
                    request.lexical_queries.add(terms=["wrong number of batches"])
                    with pytest.raises(grpc.RpcError) as malformed:
                        stub.Search(request, metadata=metadata, timeout=5)
                    assert malformed.value.code() == grpc.StatusCode.INVALID_ARGUMENT
                titles = [publication.title for publication in result.batches[0].publications]
                assert len(titles) == 4
                assert any("2031" in title for title in titles)
                assert not any("2030" in title for title in titles)
                markets = stub.SelectMarkets(pb.SelectMarketsRequest(), metadata=metadata, timeout=5)
                assert [market.id for market in markets.markets] == ["3"]
        finally:
            server.stop(0).wait()
