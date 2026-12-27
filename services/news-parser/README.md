# News and Polymarket ingestion

The active Alpha-derived [parser](run_parser.py) and [embedding service](../news-embeddings/) feed a shared PostgreSQL/pgvector index. Articles and open-market questions are searchable together, but a market question is a **hypothesis**, not a reported event.

## Storage and refresh

- The parser revisits a seven-day source window by default, records changed text as revisions and avoids embedding exact duplicates. The [embedding worker](embedder.py) batches missing current-revision vectors for Qwen3-Embedding-0.6B, storing normalized 1,024-dimensional vectors with their configuration. The default batch size is eight. The embedding phase has a time budget; unfinished work carries over. `run_parser.py --once` runs a single cycle.
- New database volumes use [schema.sql](schema.sql). The `news-schema` job applies the [Polymarket migration](polymarket_schema.sql) to new or existing volumes. Do not remove the data volume to apply it.
- [Polymarket ingestion](polymarket.py) checks up to 50 open geopolitical events by volume every 30 minutes. The latest full payloads, markets, feed state and rotation live in the same PostgreSQL database. Events that leave the feed remain archived. Temporary Gamma API failure can leave the last successful feed in use. Older SQLite history is not automatically imported.
- Active, unexpired questions enter `news` and `news_revisions` under market-specific identities. Changed wording creates a revision; repeated text does not. Raw responses remain in `polymarket_events`. Market prices and probabilities are not embedded as article text.

## Search

[NewsParser.Search](../../proto/news_parser/v1/news.proto) supports optional lexical phrases for each vector query. The [RPC implementation](news_rpc.py) uses Russian `phraseto_tsquery` and a revision GIN index. It merges candidates by article ID before reranking. A lexical match need not already have an embedding. Clients omitting lexical queries retain vector search. The retrieval window is 14 days at the requested cutoff, distinct from the parser's refresh window.

## Run

With `NEWS_DB_PASSWORD` and `NEWS_PARSER_RPC_TOKEN` set in the root environment, run from the root:

```bash
docker compose -f compose.yaml --profile discovery up -d --build news-parser polymarket-parser news-ranker news-rpc
```

This path contacts external sources and can download model weights. For a host setup, use `uv sync --project services/news-parser --locked`, a migrated `DATABASE_URL` and `EMBEDDING_BASE_URL`. `polymarket.py --watch` accepts `POLYMARKET_DATABASE_URL`, `DISCOVERY_NEWS_DSN` or `DATABASE_URL`. The RPC server also needs `NEWS_PARSER_RPC_TOKEN` and `proto/` on `PYTHONPATH`. The Compose address is `news-rpc:50055` and the default host address is `127.0.0.1:50055`.

For standalone news collection without PostgreSQL, use `uv run --project services/news-parser --locked python services/news-parser/collect_news.py --local --watch`. It writes `data/latest.json` and does not persist Polymarket locally. For integration tests, set `NEWS_PARSER_TEST_DSN` to a disposable database before running `uv run --project services/news-parser --locked pytest services/news-parser/tests`; the tests create a temporary schema.
