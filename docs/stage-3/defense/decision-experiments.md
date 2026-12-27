# Portfolio decision experiments

How does a pre-stress shift of 20 percentage points from LKOH to SBMM change the result, and what does it cost without a shock? SBMM is a priced money-market fund, not cash or a guaranteed return. These experiments compare **starting compositions**. They do not execute the [cost-aware allocation policy](../../model.md) or the [historical replay](../../research/rebalance-replay.md).

## Reproduce the synthetic oil example

From the repository root on Linux with uv and Python 3.12:

```bash
out=$(mktemp -d)
export PYTHONPATH="$PWD/proto:$PWD/services/review-agent:$PWD/services/portfolio:$PWD/services/market-data"
uv run --directory services/market-data --locked --with "$PWD/services/simulation-engine" \
  python ../../examples/hormuz_decision.py --output "$out/hormuz.json"
uv run --directory services/market-data --locked --with "$PWD/services/simulation-engine" \
  --with pytest python -m pytest -q ../../examples/test_decision_examples.py
```

[The example](../../../examples/hormuz_decision.py) builds a synthetic archive, prepares one snapshot and runs `oil_supply@1`, `oil_price@5`, `asset_response@2` and `portfolio@3`. It records the module hashes. Marks, holdings, calendar and training observations are synthetic. No broker data, Registry RPC, approval or saved `RunReport` is involved.

Inspect `variants.three-day-starts-on-session.runs` in the output. Rounded to whole RUB:

| Starting composition | Final baseline | Final stress | Maximum stress drawdown |
| --- | ---: | ---: | ---: |
| Oil | 1,000,000 | 900,000 | 40.00% |
| Diversified | 1,000,000 | 935,000 | 32.61% |
| Reserve | 1,000,000 | 975,000 | 16.13% |
| Oil with 20 pp shifted to SBMM | 1,000,000 | 920,000 | 34.29% |

The shift finishes 20,000 RUB ahead of holding under stress, but trails by 100,000 RUB at intermediate marks. A closure entirely between the synthetic valuation sessions has no asset-price effect here. This is a limitation of the modeled transmission channel. A zero shock must leave both paths identical. Daily position contributions are checked against the aggregate difference.

[Portfolio construction](../../../services/portfolio/demo_portfolios.py) permits fractional quantities for exact weights. No commissions, taxes, lot constraints, slippage or dividends apply to this composition comparison.

## Independent OFZ curve sensitivity

The first command below fetches Bank of Russia data. Skip it if a suitable rates archive is already present. See [source availability](../../../services/market-data/README.md#source-specific-availability).

```bash
uv run --directory services/market-data --locked python -m history --rates-only
MARKET_DATA_HISTORY_PATH=data/cbr-rates-history.json \
  uv run --directory services/market-data --locked --with "$PWD/services/simulation-engine" \
  python ../../examples/ofz_curve_decision.py --start 2024-02-08
```

[The curve example](../../../examples/ofz_curve_decision.py) compares 1 million RUB in a hypothetical ten-year zero-coupon bond with 20% shifted into a two-year bond. At midnight UTC on February 8, 2024, the selected February 7 curve was 12.98%, 11.88% and 11.82% at two, five and ten years. The 16% key rate and the February 6 RUONIA of 16%, published February 7, are context only. Each variant uses the same snapshot and pinned `ofz_zero_coupon@1`.

| Shift at 2 / 5 / 10 years (bp) | Shorter allocation minus original (RUB) |
| --- | ---: |
| +100 / +100 / +100 | +13,543 |
| −100 / −100 / −100 | −15,210 |
| 0 / 0 / 0 | 0 |
| +150 / +75 / 0 | −5,207 |
| 0 / +50 / +100 | +17,037 |

Reducing duration does **not** always help. When only the short end rises, the new short position loses value while the original long position is unchanged. The five-year point illustrates curve shape but has no holding. This is immediate repricing, not an actual issue price, policy announcement effect or trade. There are no coupons, carry or fees. The v1 contract covers 0.01–30 years, starting yields from −50% to +100% and shocks up to ±500 bp. A matured instrument is outside its domain.

The original offline check recorded ten cases including fractional maturity, crossing zero yield and overflow. Negative controls used incorrect basis-point conversion, multiplication in place of exponentiation and omission of the initial yield. This does not imply live Registry approval.

## Earlier service rehearsal

These are historical test notes, not a current deployment claim. The [service client](../../../examples/service_decisions.py) requires a separately provisioned isolated Compose project, Registry, Engine, Simulation Service, their databases and a local rates archive. It does not initialize them. The rehearsal used test admissions rather than independent live semantic review and a two-position demonstration OFZ module, not a real issue catalog.

The client supplied identical snapshot bytes to each comparison within a scenario family. Simulation Service persisted `RunReport` messages. The CLI linked saved pairs by run IDs to construct `comparisons`; this was not a public portfolio-comparison API.

| Rehearsal | Hold under stress (RUB) | Shift under stress (RUB) | Difference (RUB) |
| --- | ---: | ---: | ---: |
| Hormuz, three days | 900,000 | 920,000 | +20,000 |
| OFZ, short end up | 1,000,000 | 994,793.25 | −5,206.75 |
| OFZ, long end up | 914,816.37 | 931,853.09 | +17,036.73 |

The original run recorded a 1 million RUB baseline, equal paths under zero shock, reconciled contributions, rejection of a wrong module hash or damaged snapshot without report creation, and matching report hashes after an application restart for ten reports. It did not exercise the Gateway, planner or Discovery.

For an already prepared **disposable** rehearsal project only, set the import path as above and run:

```bash
uv run --directory services/market-data --locked --with "$PWD/services/simulation-engine" \
  python ../../examples/service_decisions.py --rates data/cbr-rates-history.json --output "$out/service.json"
# Restart only the isolated Simulation Service before verifying persisted results.
uv run --directory services/market-data --locked --with "$PWD/services/simulation-engine" \
  python ../../examples/service_decisions.py --verify-existing --output "$out/service.json"
```

An earlier isolated HTTP/browser fixture returned 100 RUB baseline, 90 RUB stress and a −10 RUB contribution for T. It used synthetic data, substituted model responses, a seeded dependency and a browser-to-container forwarding step. This did not establish direct external reachability. A separate T-Invest check found 21 common daily marks for LKOH, TATN, SIBN, SBER, YDEX, MTSS, NLMK and SBMM between February 16 and March 10, 2026. That is neither an exchange calendar nor evidence of full macro history.

## Evaluation criteria and references

- **Delivery:** distinguish live inputs from fixtures. Exercise supported, unsupported and missing-data requests and retrieve the original report after restart.
- **Decision quality:** hold starting wealth, calendar, horizon and inputs constant. Compare baseline and stress separately. Longer 7- and 30-day scenarios with and without compensation would test sensitivity, not assign probabilities.
- **Planning:** compare different hypotheses without preselected manifest rows. Record candidate roles and rejection reasons. Reject unknown inputs, future observations and unsupported instruments before execution.
- **Rates:** distinguish announcement, effective date and availability. A rate surprise requires contemporaneous expectations. A hypothetical 100 bp shock does not. Do not count a fund's rate exposure twice.
- **Concurrency:** compare tail latency, memory, throughput and identical outputs before increasing workers. An earlier 16-repeat warm-archive trial with `ThreadPoolExecutor` and `OPENBLAS_NUM_THREADS=1` recorded 811/785/763 runs per minute and p95 of 76/168/447 ms at 1/2/4 threads respectively (p50: 74/153/294 ms). JSON hashes matched. Hardware and RSS were not recorded. This short offline observation is not an HTTP load test or a general scaling result.

Product references: [Portfolio Visualizer backtesting](https://www.portfoliovisualizer.com/backtest-portfolio) for comparable columns and drawdown, [Monte Carlo](https://www.portfoliovisualizer.com/monte-carlo-simulation) for separating probabilistic and historical assumptions, and [MSCI risk management](https://www.msci.com/data-and-analytics/risk-management-solutions) for connecting factors to holdings. These are design references, not performance baselines or claims of model equivalence.
