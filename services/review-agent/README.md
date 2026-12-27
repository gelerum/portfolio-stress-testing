# Review Agent

[ReviewAgent.Review](../../proto/review_agent/v1/review.proto) accepts an exact Registry reference (`id`, `version`, `sha256`), not a test suite supplied by the generator. It returns the verdict, reason and Registry review ID. This is a gate for a particular implementation, not evidence that the underlying economic model predicts market outcomes.

## Decision procedure

The semantic reviewer reads the original Engine README and, for relevant fixtures, the original regional or Hormuz conventions as model inputs. Treat edits to those files as changes to review behavior. The English [Engine guide](../simulation-engine/GUIDE.md), [regional reference](../module-registry/modules/base/REFERENCE.md) and [Hormuz walkthrough](scenarios/HORMUZ.en.md) are for readers and are not injected into prompts.

1. Map the module ID to a role in the [event catalog](scenarios/event-catalog.json). [Check selection](scenario_catalog.py) requires at least two distinct executable events. An unknown ID or inadequate coverage fails before fetching the candidate. Otherwise the [server](server.py) reads `GetForReview` and checks identity and digest.
2. The [runner](scenario_runner.py) executes the retrieved bytes on the selected local snapshots and required [component suites](scenarios/review-policy.json). A failed check records a negative verdict with the discrepancy.
3. Only after the executable checks pass does [semantic review](semantic_review.py) send the definition and review evidence through the LLM Gateway. This is a separate model judgment, not a proof or a human audit. A provider error can terminate the RPC without a recorded verdict.
4. `RecordReview` records the decision. A passing review permits the exact candidate in its originating run. Reuse requires explicit approval. A later negative record does not itself revoke an existing admission. Corrected bytes need a new version. See [Registry semantics](../module-registry/modules/README.md).

## Four levels of coverage

The catalog maps **event → influence channel → role → implementation**. For example, a Hormuz closure affects the oil market, which needs a Brent repricing role implemented by a particular `oil_price` version. A new version of the same ID inherits the role mapping; a new ID needs an explicit mapping. The Builder does not select tests.

The catalog includes synthetic disruptions, changes in productive capacity, weather events, rate moves, coupon payments, defaults and equity shocks. Each suite checks a contract, not every channel in one end-to-end run. A role that only reads a baseline may be tested on different snapshots without responding to a shock. [Historical checkpoints](historical/README.md) are descriptive cases and do not count toward the executable minimum.

## Scoring

The [scoring policy](scenarios/scoring-policy.json) and [implementation](scenario_scoring.py) compare each numerical series independently. For actual values $a_t$ and reference values $r_t$, the acceptance metric is

$$
100\,\frac{\max_t |a_t-r_t|}{\max_t |r_t|} \leq 1.
$$

This is a **1% tolerance against the peak absolute reference**, not a 1% relative error at every point. It can hide a large relative error near zero. All-zero references require exact zeros. `exact_zero_dates` protects individual points; the policy also protects reference zeros for `transit_flow` and `hormuz_scenario_flow`. Boolean values, error codes and `exact: true` invariants must match exactly. Passing cases cannot average away failures.

`mape_pct` is the mean absolute percentage error and is unavailable if any reference is zero. `nrmse_pct` is 100 times RMSE divided by reference RMS and is unavailable for an all-zero reference. Both are diagnostics, not acceptance thresholds.

### Test the response separately from the level

A case with `baseline_drivers` removes stress periods from named drivers while retaining defaults. The runner compares stress minus baseline on the same calendar, inputs, initial state and dependencies. Provide an independently derived difference in `expected.series`. The 1% scale is then the **reference effect**, not the much larger asset price. Evidence includes both specification hashes and the common snapshot hash.

`equity_event_v1` expands reference price/effect pairs across contract tickers. `regional_event_v1` draws fields and base inputs from a digest-pinned component fixture and applies event-specific inputs and expected values. Expectations should not be derived by running the candidate itself.

## Add or inspect a fixture

Suites live in `scenarios/<suite>/v<N>/`. Suite versions are independent of module versions. See [oil supply v2](scenarios/hormuz-oil-supply/v2/suite.json) and [transit v2](scenarios/hormuz-transit/v2/suite.json).

1. Create a new suite version when changing inputs, expectations or contracts. Keep `id` stable, advance `version`, specify `target` and provide dated values or an expected error for each case.
2. Pin snapshot bytes and dependency references. Version generated fixtures such as `regional_asof_v1` or `hormuz_market_v*` rather than silently changing old generators. Include every referenced file.
3. Test a known good and a known incorrect formula. Bind the suite in the relevant event channel or component policy. One suite cannot count as two events. Exporting the module catalog does not update review policy.

Evidence records event and channel IDs and hashes of the catalog, policies, suites, module, snapshots and specifications. Pinned dependencies used in a fixture need their own admission in a live calculation.

From `services/review-agent`, omit an explicit suite path to exercise the required policy. These commands do not call the semantic reviewer or record approval:

```bash
uv run --locked python scenario_runner.py ../module-registry/modules/base/oil_supply.v1.yaml
uv run --locked python scenario_runner.py ../module-registry/modules/base/oil_price.v5.yaml
uv run --locked python scenario_runner.py ../module-registry/modules/base/portfolio.v5.yaml
uv run --locked pytest -q
```

An explicit path is diagnostic only. For example, append `scenarios/hormuz-oil-price/v1/suite.json` when investigating earlier `oil_price` versions. Inspect `passed` and individual cases, not just a plausible price.

## Numerical regression examples

The [Hormuz fixture](hormuz_fixture.py) uses synthetic world supply of 100 million barrels/day, transit of 20 and Brent at 80 USD/barrel. A Friday-to-Sunday closure tests persistence across the weekend; position marks update on Friday and Monday. Synthetic training pairs and known sensitivities isolate formula behavior from provider availability.

Earlier price implementations illustrate intermediate overflow, rounding close to a unit ratio and behavior at the representability boundary. A tiny base price of `1e-300` with supply ratio `1e-310` and elasticity one should give about `1e10`, even though the reciprocal alone overflows. Other cases exercise near-equal logarithms in demand calculations and cancellation in signed portfolio contributions. A passing current implementation does not retroactively change earlier verdicts.

## Service integration

Configure `REGISTRY_REVIEWER_TOKEN` for Registry and Review, a distinct `REVIEW_WORKFLOW_TOKEN`, and `REVIEW_MODEL` in the [root environment](../../.env.example). The internal endpoint is `review-agent:50051`. Allow a deadline for the model call. From the root on a provisioned system:

```bash
docker compose -f compose.yaml --profile builder --profile review up -d --build module-builder review-agent
docker compose -f compose.yaml --profile workflow-example run --rm --build module-workflow-example
```

The [workflow client](../../examples/module_workflow.py) sends the task to Builder, the reference to Review and the origin UUID to Resolve, then verifies the YAML digest. It writes Registry state and can incur model costs. For [Registry integration tests](tests/test_registry_integration.py), use the Registry development environment and set `REVIEW_TEST_REGISTRY_DSN` only to a disposable PostgreSQL database. The test substitutes the model but writes to the database.
