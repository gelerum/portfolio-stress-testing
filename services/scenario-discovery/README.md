# Scenario Discovery

Discovery selects portfolio-related publications and global market hypotheses. It produces candidate descriptions with source IDs, not approved calculation plans. [Scenario Agent](../scenario-agent/README.md) handles planning only after selection.

## Offline example

From the repository root:

```bash
uv run --directory services/scenario-discovery --locked python run_scenarios.py --mode demo
```

This mode uses [sample publications](examples/news.json), example portfolios and templates without contacting news or model providers. The console displays portfolio hypotheses and illustrative global events in Russian. `docker compose -f compose.yaml --profile tools run --build --rm scenario-discovery` runs the one-shot demo image, not the Scenario Agent RPC server.

## Live retrieval

[ScenarioDiscovery.Recommend](../../proto/discovery_rpc/v1/discovery.proto) accepts a portfolio JSON snapshot. The portfolio branch can return up to two hypotheses; the global branch selects up to two from open Polymarket questions. The console shares a global selection across portfolios in a run. Sparse inputs may produce fewer results. Discovery queries [News Parser](../news-parser/README.md) via gRPC rather than reading PostgreSQL directly.

1. [Input readers](src/scenario_discovery/input_files/) validate Excel or JSON and calculate weights from total position values in portfolio currency. The sample `Portfolio` sheet has metadata in rows 1–2, headers in row 4 and holdings from row 5.
2. [Factor mapping](src/scenario_discovery/scenarios/factors.py) uses known shares and applicable issuer profiles. Bonds contribute to a rates factor. Unmapped holdings still affect the total value denominator.
3. [Query construction](src/scenario_discovery/scenarios/news_queries.py) combines factors, sectors and individual issuers or issues. The service uses portfolio weights to prioritize queries within a channel. Reviewed aliases and ISINs can improve lexical matching. News Parser merges vector and full-text candidates from revisions available at the cutoff.
4. [Reranking](src/scenario_discovery/scenarios/retrieval.py) evaluates query/article pairs. A nonpositive margin is discarded before weighting. For a positive margin $m$ and query weight $w$, the score is $w/(1+e^{-m})$. Keep the best score per article. This is a ranking score, not a probability.
5. [Event grouping](src/scenario_discovery/scenarios/news_events.py) clusters similar headlines over a short interval, keeping differing figures or recognized directions apart. Up to eight groups can reach generation. Multiple sources are not necessarily independent corroboration.
6. [Generation](src/scenario_discovery/scenarios/llm.py) requests structured event context and conditional outcomes through the [LLM Gateway](../llm-gateway/README.md). Code validates the response and formats the public `title`. A plausible headline still does not determine the size of a price shock.

With a configured `MARKET_DATA_RPC_TARGET`, a supported SBER example can compare a reported move and price with two archived MOEX closes. [The close-move recipe](src/scenario_discovery/scenarios/close_move.py) rejects inconsistent evidence. Agreement checks the move, not its cause.

## Configuration and console modes

For the [service stack](../../README.md#configure-a-local-service-stack), configure `NEWS_DB_PASSWORD` (at least 16 URL-safe ASCII characters), `NEWS_PARSER_RPC_TOKEN` (at least 32 ASCII letters or digits), `DISCOVERY_RPC_TOKEN`, model credentials and `DISCOVERY_LLM_MODEL`. Match the configured model in Codex mode. First startup may download Qwen weights; wait for indexing before evaluating retrieval.

| Host variable | Default endpoint |
| --- | --- |
| `DISCOVERY_LLM_BASE_URL` | `http://127.0.0.1:8088/v1` |
| `NEWS_PARSER_RPC_TARGET` | `127.0.0.1:50055` |
| `DISCOVERY_RANKER_URL` | `http://127.0.0.1:8095` |

Compose clients use `http://llm-gateway:8080/v1`. Logs distinguish retrieval and ranking time, generation with retries, and portfolio/global branch duration.

Running the console without `--mode demo` may start Compose or local collection. `--full-stack` requires Docker, PostgreSQL/pgvector, ingestion, Qwen embeddings and reranking. `--local` uses lighter RSS/Telegram collection and E5 CPU retrieval, not the same ranking pipeline. Set up `services/news-parser` with uv first. A recent local collection can be reused for 30 minutes; on collection failure the console may use available articles from the last 14 days. The global market feed requires News Parser RPC outside demo mode.

From `services/scenario-discovery`, use these options with `uv run --locked python run_scenarios.py`:

- `--portfolio examples/portfolios/oil_portfolio.xlsx` selects one workbook; repeat for multiple portfolios.
- `--as-of 2026-11-28T12:00:00+07:00` specifies the evaluation time.
- `--news examples/news.json` selects a file; LLM mode still needs a generator.
- `--custom "Unexpected supply disruption"` passes text through without retrieval or generation.

Run the component suite from the repository root with the shared modules on the import path:

```bash
PYTHONPATH="$PWD/proto:$PWD/services/company-profiler:$PWD/services/portfolio" uv run --directory services/scenario-discovery --locked --with pytest python -m pytest -q tests
```

Known test limitation: `test_gateway_to_discovery_to_news_with_normalization` currently passes a mock rather than a byte key to the Gateway's prepared-ticket path. This prevents that test from completing its integration assertions.
