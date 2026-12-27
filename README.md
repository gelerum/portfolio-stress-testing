# Portfolio Stress Testing

Explore how oil supply disruptions, interest rate changes and other shocks affect a portfolio. The simulator prices the baseline and stress scenarios on the same market snapshot. For supported portfolios, it also compares holding the original positions with rebalancing once before the shock.

![Demo portfolio in the web client: select an oil supply shock, inspect its impact and compare four shock sizes.](docs/assets/scenario-workflow.png)

In this demo, a 5% increase in oil supply puts the portfolio **438.44 RUB above baseline**. A 5% cut puts it **484.59 RUB below**. The Russian-language interface shows both results side by side.

## What if the Strait of Hormuz closed for three days?

In this separate, synthetic experiment, four portfolios start at **1,000,000 RUB** each. The model translates the interruption in oil flows into a supply shock, then calculates the oil price response, changes in individual holdings and the value of each portfolio.

![Four synthetic portfolios rise during the February 27–March 1 closure and finish below the flat baseline on March 2. The oil portfolio rises the most and finishes last.](docs/assets/hormuz-stress.png)

| Starting portfolio | During closure (RUB) | Final value (RUB) | vs. baseline (RUB) | Max drawdown |
| --- | ---: | ---: | ---: | ---: |
| Oil equities | 1,500,000 | 900,000 | −100,000 | 40.00% |
| Oil → SBMM (20 percentage points from LKOH) | 1,400,000 | 920,000 | −80,000 | 34.29% |
| Diversified | 1,387,500 | 935,000 | −65,000 | 32.61% |
| Reserve (60% SBMM) | 1,162,500 | 975,000 | −25,000 | 16.13% |

**The ranking reverses after reopening.** Moving 20 percentage points from LKOH into the SBMM money-market fund leaves the portfolio 100,000 RUB behind the oil portfolio during the closure but 20,000 RUB ahead at the end. The oil portfolio loses 10% relative to baseline but falls 40% from its peak.

The [experiment](docs/stage-3/defense/decision-experiments.md#reproduce-the-synthetic-oil-example) uses synthetic prices, holdings and valuation dates. It compares starting allocations, not executed trades. The results are conditional on the model assumptions, not a forecast or investment advice.

## System architecture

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

## Run the Hormuz experiment

From the repository root on Linux, use Python 3.12 and [uv](https://docs.astral.sh/uv/). The first run may download dependencies. No credentials, database, market archive or model provider are required.

```bash
out=$(mktemp -d)
PYTHONPATH="$PWD/proto:$PWD/services/review-agent:$PWD/services/portfolio:$PWD/services/market-data" \
  uv run --python 3.12 --directory services/market-data --locked --with "$PWD/services/simulation-engine" \
  python ../../examples/hormuz_decision.py --output "$out/hormuz.json"
python3 - "$out/hormuz.json" <<'PY'
import json, sys

with open(sys.argv[1]) as report:
    runs = json.load(report)['variants']['three-day-starts-on-session']['runs']
for name, run in runs.items():
    final = run['series'][-1]
    print(f"{name:16} {final['stress_rub']:,.0f} RUB  ({final['delta_rub']:+,.0f} vs. baseline)")
PY
```

The [script](examples/hormuz_decision.py) writes all five dates, position contributions and module hashes to `$out/hormuz.json`. It runs the calculation locally without starting the web client. For the UI, see [Configure a local service stack](#configure-a-local-service-stack).

## Try the calculation engine

<!-- markdownlint-disable MD033 -->
<details>
<summary>Minimal example: evaluate a single position without the portfolio pipeline</summary>
<!-- markdownlint-enable MD033 -->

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

</details>

## How a report is built

The [architecture diagram](#system-architecture) shows the portfolio calculation path. [Discovery](services/scenario-discovery/README.md) runs separately from submission. The Gateway passes the selected server-side hypothesis or custom text, not a request to find a similar event. The planner checks the portfolio revision and model requirements. The Engine runs supplied specifications without querying providers or a database.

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
