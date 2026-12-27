# Scenario Agent

The [planner](scenario_workflow.py) turns a supported selection into a calculation contract. It receives a prepared ID, the server's copy of an issued recommendation or custom text, together with the portfolio identity and digest. [Simulation Service](../simulation-service/README.md) calls `ScenarioPlanner.BuildScenario` and owns execution and storage. The planner is not a trading agent.

## Planning and coverage

A recommendation is not a price model. The same narrative can admit a narrower measurable result, require parameters or have no supported calculation. Examples:

| Input | What a matching contract can calculate |
| --- | --- |
| Explicit equity price change | Reprice the specified holdings against unchanged baseline marks. The magnitude is an assumption. |
| Repeat a historical close move | Read two archived closes, check the rounded card movement and apply their exact ratio. This does not predict repetition. |
| Change in lending rate | Conditional gross interest sensitivity for a specified or normalized exposure, not the issuer's equity value. |
| Restricted tanker flow | A quantity or parameter sensitivity under stated assumptions, not automatically a Brent or portfolio shock. |

Use the original `rec-` ID from the issuing Gateway. Searching again by title can produce a different hypothesis. A matching manifest entry does not publish a card. Direct equity recipes check dates, tickers, magnitudes and applicable drivers. Historical checks precede building a missing role. A failed match does not authorize substitution of a related news story.

For model-assisted planning, the LLM proposes a structured interpretation. Code checks the evidence, parameters, applicable contract, data coverage and module eligibility. Some paths use explicitly illustrative grids; do not treat these as empirical estimates. `SCENARIO_AUTO_PARAMETERS` controls optional automatic parameter handling. A substantive planning rejection can trigger one revised proposal for the same hypothesis under the remaining deadline. Transport failures are not evidence that a different hypothesis should be used.

A `planning_gap` indicates a missing link, not zero impact. See [Gateway outcomes](../api-gateway/README.md#submit-and-retrieve-a-run) for synchronous versus queued behavior. Distinguish an unavailable observation from an unsupported financial mechanism: adding prices cannot establish how an event affects those prices.

## Missing modules

A plan may request up to four missing roles. The [Builder](../module-builder/README.md) receives a contract for each. Review selects tests independently of the Builder. Following a recorded `FAILED` verdict with a usable repair hint, `_build_and_review` can request one new version of the same role under the same contract. The replacement needs its own review. A second rejection, missing feedback or an RPC failure does not authorize bypassing review.

The [Registry](../module-registry/src/t_module_registry/store.py) resolves exact ID, version and digest. A passed review can yield `AUTO_VERIFIED` for the originating run. Reuse requires `DEVELOPER_APPROVED`. An operator can inspect `RunReport.context.generated_modules` for the exact reference and review ID and use the [library client](../../examples/local_library.py) for explicit approval. Pin an approved reference in `modules` instead of leaving the role in `missing_modules`.

## Manifest contract

The outer shape is `{"schema_version": 1, "scenarios": []}`. The [default file](scenarios.empty.json) does not seed a portfolio scenario. See `_load_manifest`, `_prepare` and `_comparison_request` in [scenario_workflow.py](scenario_workflow.py) for validation and routing.

| Fields | Meaning |
| --- | --- |
| `scenario_id`, `kind`, `title`, `description`, `source_ids` | Identity, portfolio or global scope, description and source references. |
| `source`, `assumptions` | Evidence and explicitly conditional inputs carried into the report. |
| `portfolio_snapshot_id`, `portfolio_sha256` | Exact published revision. Changing the bytes requires rechecking the entry. |
| `history_start`, `bindings` | Archive history start and dataset/unit mapping for each observation, with applicable lag or carry rules. |
| `base`, `stress_drivers` | Engine specification without embedded modules and overrides of existing drivers. Keep quantities fixed across the shock and supply explicit sessions where required. |
| `market_baselines` | Shared archived marks and their declared target drivers or initial values. A maximum age can constrain acceptable observations. |
| `variant_group` | Up to six labeled variants with common portfolio, baseline, bindings, horizon and references but distinct overrides. Each has its own ID. |
| `direct_equity_recommendation` | Opt into a matching direct price recipe with unit baseline ratios and point-in-time `moex.close.<TICKER>` bindings in `RUB/share`. |
| `custom_oil_supply` | Opt into a vetted supply template with a baseline ratio of one and a bounded `supply_ratio` override. |
| `modules`, `missing_modules` | Pinned references or role contracts with requirements and outputs or contributions. |

A portfolio branch must provide `position_value_<TICKER>` for each modeled holding. A shorter `endDate` is allowed only on suitable plans and shortens both branches. The fixed weekly demo schedule is not an exchange calendar generator.

## Configuration and offline checks

Use the [root Compose instructions](../../README.md#configure-a-local-service-stack). Configure [Portfolio](../portfolio/README.md), the local archive, `SCENARIO_MANIFEST_HOST_PATH`, `SCENARIO_PLANNER_MODEL` (defaults to `DISCOVERY_LLM_MODEL` in Compose) and separate Gateway, planner, Registry, Market Data, Builder and Review credentials from [the template](../../.env.example). Ensure the manifest and snapshot mounts are readable by the configured container users. Refreshing history is a separate provider operation; do not refresh during a reproducibility check.

From the root on Linux:

```bash
PYTHONPATH=proto:services/portfolio:services/scenario-agent uv run --project services/scenario-agent --locked --with pytest python -m pytest -q services/scenario-agent
```

These component tests do not exercise live model providers or establish that arbitrary text produces a numerical report.
