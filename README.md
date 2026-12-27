# Portfolio Stress Testing

A portfolio stress-testing prototype that compares a baseline with a specified shock on the same market snapshot. For supported portfolios, it also compares holding the original positions with a single rebalance **before** the shock.

The distinction matters: a trade can reduce losses under stress and still cost money in the baseline. The report separates these effects, identifies the positions included in the calculation and records the assumptions behind it. If the scenario only supports a physical quantity or an issuer sensitivity, that result is not a portfolio valuation.

The project is for developers and analysts exploring conditional scenarios. It does not estimate the probability of an event, recommend trades or send orders. A news item is a hypothesis, not a calibrated price response.

## Try the calculation engine

Run from the repository root with Python 3.12 and [uv](https://docs.astral.sh/uv/). The first run may download locked dependencies. This example needs no credentials, database, market archive or model provider.

```bash
uv run --project services/simulation-engine --locked python - <<'PY'
import json
from simulation_engine import simulate

spec = {
    'schema_version': '1',
    'timeline': {'start': '2026-01-12', 'end': '2026-01-12', 'sessions': ['2026-01-12']},
    'fields': {k: {'kind': 'number', 'unit': u} for k, u in
               [('mark', 'RUB'), ('factor', '1'), ('value', 'RUB')]},
    'drivers': {'mark': {'default': 100}, 'factor': {'default': 1}},
    'modules': {'reprice': {'outputs': {'value': {'op': 'multiply', 'args': [
        {'op': 'current', 'name': 'mark'}, {'op': 'current', 'name': 'factor'}]}}}},
}
snapshot = json.dumps({'schema_version': '1', 'version': 'illustration-v1',
                       'cutoff': '2026-01-12T00:00:00Z', 'series': {}}).encode()
for label, factor in [('base', 1), ('stress', 0.93)]:
    spec['drivers']['factor']['default'] = factor
    result = simulate(json.dumps(spec).encode(), snapshot)
    print(label, f"{result.days[0].values['value']:.2f} RUB")
PY
```

```text
base 100.00 RUB
stress 93.00 RUB
```

This is a one-day, one-position illustration. The 7% decline is an **input**. The interpreter evaluates the formula twice; this example deliberately bypasses planning, module admission and report storage. See the [Engine guide](services/simulation-engine/GUIDE.md) for historical inputs, lags and fitting.

For a full portfolio example without external services, [run the synthetic Hormuz comparison](docs/stage-3/defense/decision-experiments.md#reproduce-the-synthetic-oil-example). On the same five dates, shifting 20 percentage points from LKOH to SBMM before the shock trails the original portfolio by 100,000 RUB at intermediate marks but finishes 20,000 RUB ahead. These are fixture results for two starting compositions, not actual trades.

## How a report is built

```mermaid
flowchart TD
    UI[React client] -->|HTTP| G[API Gateway]
    G -->|Explicit refresh| D[Scenario Discovery]
    G -->|Submit or read| S[Simulation Service]
    S -->|Jobs and reports| DB[(PostgreSQL)]
    S -->|BuildScenario| A[Scenario Agent]
    A -->|Check coverage| M[Market Data]
    A -->|Missing role| B[Module Builder]
    A -->|Request review| R[Review Agent]
    B -->|Register| V[Module Registry]
    R -->|Record verdict| V
    S -->|Resolve exact versions| V
    S -->|Prepare snapshot| M
    S -->|Compile and execute each branch| E[Simulation Engine]
```

The diagram shows the portfolio calculation path. [Discovery](services/scenario-discovery/README.md) runs separately from submission. The Gateway passes the selected server-side hypothesis or custom text, not a request to find a similar event. The planner checks the portfolio revision and model requirements. The Engine runs supplied specifications without querying providers or a database.

| Start here | What to inspect |
| --- | --- |
| [Gateway API](services/api-gateway/README.md) and [web client](services/frontend/README.md) | Catalog refresh, selection, retrying a request and reopening a report |
| [Scenario Agent](services/scenario-agent/README.md), [module library](services/module-registry/modules/README.md) and [Review Agent](services/review-agent/README.md) | Supported contracts, missing roles, independent review and run-scoped admission |
| [Simulation Service](services/simulation-service/README.md) | PostgreSQL work queue, recovery, branch comparison and report persistence |
| [Model and interpretation](docs/model.md) | Attribution, coverage, whole lots, fees, drawdown and historical VaR |
| [Historical replay](docs/research/rebalance-replay.md) | A separate price-only experiment comparing five allocation rules over six half-years |

## Run the checks

Each Python project has its own manifest and lockfile. These commands exercise the interpreter and local RPC, the HTTP boundary and the reporting code respectively:

```bash
uv run --project services/simulation-engine --locked --extra rpc python -m pytest -q services/simulation-engine/tests
uv run --project services/api-gateway --locked python -m pytest -q services/api-gateway/tests
uv run --project services/simulation-service --locked python -m pytest -q -rs services/simulation-service/tests
```

Database tests skip without an isolated test database. For the cross-service fixture, use Linux, Bash and Docker Compose v2 with build and image access:

```bash
bash scripts/release-smoke.sh
```

The [smoke test](scripts/test_release_smoke.py) uses HTTP, the queue, Scenario Agent, Engine and a temporary PostgreSQL instance. It substitutes external dependencies, including Registry and market responses. The expected outcomes are a complete report (2/2 positions, −5 RUB), a partial report (1/2, −10 RUB) and a blocked selection with no report. It recreates application instances and checks the stored protobuf digests; PostgreSQL stays up. The script uses a separate Compose project and removes its volumes on exit. On Linux, `SMOKE_BUILD_NETWORK=host` is a build-only option for environments with Docker DNS problems.

The [release workflow](.github/workflows/release-smoke.yml) also builds the frontend. The [geopolitical regression workflow](.github/workflows/geopolitical-regression.yml) checks offline behavior. Neither establishes live provider coverage or financial accuracy.

## Configure a local service stack

The full stack is an operator-configured environment, **not** a seeded demo. The [Compose file](compose.yaml) defaults to an empty scenario manifest. A clone alone does not provide a populated Registry, provider credentials or the local market history. Use the example above for a self-contained first run.

1. From the root, create `.env` only if absent: `test -e .env || (umask 077; cp .env.example .env)`. Keep it private (`chmod 600 .env`). Use distinct RPC tokens and set the news, company profile, Registry and run-results database passwords listed in [`.env.example`](.env.example). Do not publish expanded Compose configuration or request logs.
2. Configure [Portfolio](services/portfolio/README.md), a matching `SCENARIO_MANIFEST_HOST_PATH`, `MARKET_DATA_HISTORY_HOST_DIR` containing `market-history.json`, and the exact module references required by the plan. Check read permissions for container users. The [main archive](services/market-data/README.md) is refreshed separately; dedicated workers can seek and verify missing MOEX closes.
3. For live recommendations, configure the [LLM Gateway](services/llm-gateway/README.md) and model selection. [News and Polymarket inputs](services/news-parser/README.md) share PostgreSQL with pgvector. [Company Profiler](services/company-profiler/README.md) supplies versioned issuer context. Model calls and ingestion can send data to external services and incur costs. Use synthetic holdings for evaluation.
4. Review the selected services before starting them. These commands explicitly select the base file rather than an automatic local override:

```bash
docker compose -f compose.yaml --profile recommendations --profile simulation config --services
docker compose -f compose.yaml --profile recommendations --profile simulation up --build
```

The default local endpoints are the [web client](http://127.0.0.1:8081) and [scenario catalog](http://127.0.0.1:8001/api/v1/scenarios). The two profiles include the LLM Gateway, news pipeline and Registry dependencies. `discovery`, `llm` and `registry` can also be selected separately. `legacy-demo` runs an older, synchronous path with different inputs; it is not a fallback for missing data.

## Reading the evidence

A successful run establishes that a particular contract executed on particular inputs. The [historical checkpoint tool](services/review-agent/historical/README.md) compares supplied paths with dated observations; those comparisons are separate from synthetic module checks. A repeatable report does not establish that the shock is plausible or that a historical association is causal. In the [LKOH/SBMM experiment](docs/research/rebalance-replay.md), the upfront shift reduced drawdown in all six windows at 10 basis points per side, yet finished **53,381 RUB behind holding** in the first window. The experiment uses simulated close-price fills, not broker executions.

Source is organized under [services](services/), with shared [protobuf contracts](proto/), [experiments](examples/) and [historical prototypes](legacy/). The [design drawing](docs/scheme.drawio) describes a target architecture; use Compose and the service guides for runtime boundaries. No repository-wide license is specified. Existing [third-party notices](legacy/alpha/THIRD_PARTY_NOTICES.md) and provider terms still apply.
