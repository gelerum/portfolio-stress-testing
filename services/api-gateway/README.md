# API Gateway

[Gateway](gateway.py) exposes the HTTP API used by the [web client](../frontend/README.md). It reads the configured [Portfolio snapshot](../portfolio/README.md), binds a selection to its exact bytes and calls gRPC services. Module selection, market data preparation and valuation happen downstream.

## Live recommendations over gRPC

Follow the [stack configuration](../../README.md#configure-a-local-service-stack). The recommendations profile connects to Scenario Discovery, News Parser, Company Profiler and the LLM Gateway. Configure separate `NEWS_DB_PASSWORD`, `NEWS_PARSER_RPC_TOKEN`, `DISCOVERY_RPC_TOKEN` and portfolio and profile credentials. A browse-only deployment can display hypotheses without a connected runner. `planningRequired` and `customScenarioSupported` describe possible requests, not guaranteed results.

```bash
curl -fsS http://127.0.0.1:8001/api/v1/scenarios
```

| Method and path under `/api/v1` | Behavior |
| --- | --- |
| `GET /portfolio` | Educational holdings summary, not an account export. No instrument UIDs or share counts. |
| `GET /scenarios` | Read the current catalog. A new revision can start with prepared cards or a starter hypothesis. Reading does not start a new Discovery search. |
| `GET /scenarios/prepared` | Inspect prepared plans separately. `limitedPortfolioCoverage` flags known exclusions. A `preparedTicket` binds the card to a portfolio revision, not to guaranteed successful execution. |
| `POST /scenarios/refreshes` | Submit `{}` or a `portfolioSnapshotId` plus `exclude` array. Returns HTTP 202 and `id`. Matching concurrent requests share the task; conflicting filters return 429. |
| `GET /scenarios/refreshes/{id}` | `running`, `completed`, `unchanged` or `failed`. Read the catalog again after `completed`. |

Search runs in a background thread. Empty results and failures leave the old catalog intact. A nonempty replacement may contain fewer than four cards. Filtering by ID, normalized title and source IDs may exclude a distinct hypothesis about the same source; it cannot detect every paraphrase. Refresh status is process-local (up to 32 completed results for an hour).

With `DISCOVERY_ISSUED_DB`, SQLite stores the catalog, history and exact issued JSON. Without it, process restart loses this state and the in-memory recommendation cache holds at most 1,024 entries for up to one hour. `rec-` identifiers refer to server-side selections, not client-authored formulas. The Gateway forwards the selected hypothesis rather than rerunning Discovery. Timing signals include `elapsed_ms` in logs and `discovery:first-runnable-catalog` and `discovery:fresh-catalog` in the browser.

## Submit and retrieve a run

For an `asyncRuns: true` catalog, send `POST /api/v1/runs` with `Content-Type: application/json` and a fresh UUID in `Idempotency-Key`. The following is the **shape** of a prepared request. Replace each placeholder with values from the same catalog; omit `preparedTicket` if absent.

```json
{
  "portfolioSnapshotId": "<catalog portfolioSnapshotId>",
  "scenarioId": "<candidate id>",
  "preparedTicket": "<candidate preparedTicket>"
}
```

Supply exactly one of `scenarioId` and `description`. Custom text requires Discovery mode. Only eligible prepared scenarios accept `endDate` (`YYYY-MM-DD` from `selectableEndDates`); omission uses the full period. A malformed date returns 400. An unsupported horizon can produce synchronous 422 or asynchronous `blocked` with `scenario_horizon_unavailable`.

1. HTTP 202 means the job was accepted, not that the report exists. Keep `runId` and `reportReceipt` private. If the response is lost, resend the **same body and key**. Reusing an accepted key with a different selection, including a different horizon, can return 409.
2. Poll `GET /api/v1/runs/{runId}` with `X-Report-Receipt` set to the receipt. Nonterminal states are `queued`, `preparing` and `executing`. Retry a failed read rather than submitting a new job.
3. For `complete` or `partial`, send `GET /api/v1/reports/{runId}` with the same header. This reads the saved report without rerunning the model. For `blocked` or `failed`, inspect the reason code instead. See the [queue lifecycle](../simulation-service/README.md#run-lifecycle).

The receipt is bound to the run and current portfolio digest. Changing the snapshot or relevant service secret can prevent reopening an older report. Client-facing retrieval requires report provenance (the passport). Receipts are omitted from the UI export. These checks are not a multi-user identity system.

## Compatibility paths

Without an idempotency key, POST remains synchronous: the configured runner calls `ScenarioRunner.RunScenario`; standalone agent mode without that runner calls `ScenarioAgent.RunScenario`. See the [planning contract](../scenario-agent/README.md). File-based agent mode needs `DISCOVERY_PORTFOLIO_PATH`, the same portfolio bytes as the planner, a read-only server catalog and matching service credentials. A file's `available` flag is not a readiness probe.

For the older catalog adapter, run `services/scenario-discovery/.venv/Scripts/python.exe services/api-gateway/connect_discovery.py --demo` in PowerShell from the root after setting up Discovery. It uses `oil_portfolio.xlsx` and illustrative events. `--export-only` updates the file instead of starting the Gateway; `SCENARIO_CATALOG_PATH` overrides its location. The local catalog endpoint defaults to port 8000. This adapter and the `legacy-demo` Compose profile are separate from the durable run workflow.
