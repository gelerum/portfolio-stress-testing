# Block 05: developing and admitting calculation modules

A module provides a versioned rule, not a complete scenario. For example, a module can convert a regional coffee harvest loss into a world supply change. The scenario supplies the region, timing, magnitude and price sensitivity. The Engine computes the trajectory using a supplied snapshot.

## Interfaces

| Component | Input | Output |
| --- | --- | --- |
| [Shared library](../../services/module-registry/modules/README.md) | Named fields, units, observations and expressions | Versioned YAML. [Hormuz](../../services/review-agent/scenarios/HORMUZ.en.md) is a use case, not a separate library. |
| [Builder](../../proto/module_builder/v1/builder.proto) | Run UUID, role ID, version, requirements, expected outputs and contributions | A validated draft registered as `ModuleRef(id, version, sha256)`. |
| [Scenario runner](../../services/review-agent/scenario_runner.py) | Candidate bytes, pinned fixtures and dependencies, expected values or errors | Actual daily results and per-case checks using the Engine. |
| [Review](../../proto/review_agent/v1/review.proto) | Exact candidate reference | Independently selected checks, then semantic review if eligible. A recorded decision includes `review_id`, verdict and reason. |
| [Registry](../../proto/module_registry/v1/registry.proto) | Version bytes, run identity, review evidence and explicit approvals | Admission history and exact YAML for authorized `Resolve` requests. |

## From a hypothesis to execution

1. The planner selects applicable roles and data. A 10% loss of coffee output in the Americas is an explicit assumption, not a prediction inferred from drought headlines.
2. For a [missing role](../../services/scenario-agent/README.md#missing-modules), Builder can submit an `UNVERIFIED` candidate. The [review policy](../../services/review-agent/README.md) requires applicable versioned checks maintained separately from generation. A newly invented role without tests is not self-approving.
3. A passed review permits `AUTO_VERIFIED` use in the originating run. Reuse requires explicit `Approve` tied to a passing review of the exact version. Later failures do not erase earlier records.
4. Simulation Service resolves references and sends the assembled specification to Engine. Field dependencies connect harvest, supply change and price. See the [workflow client](../../examples/module_workflow.py), [base-library tests](../../services/review-agent/tests/test_base_library.py) and [earlier version checks](module-development-check.md).

The [catalog](../../services/module-registry/modules/catalog.json) describes local contracts, not the contents of a deployment's Registry. The [operator client](../../examples/local_library.py) separates `register`, `review`, `approve` and `resolve`. Review the exact version, digest and evidence before any approval. Successful offline fixtures do not populate Registry.

## Examples

Start with the [offline coffee and nickel examples](../../services/module-registry/modules/base/REFERENCE.md#reproduce-a-synthetic-chain). In the second coffee fixture a loss of 200,000 tonnes in Africa raises the synthetic price from 200 to 208 US cents/lb. The [service example](../../examples/base_coffee_demo.py) additionally requires the three coffee modules admitted in the same Registry, a built client image and [configured services](../../services/simulation-service/README.md).

The [electricity fixture](../../services/review-agent/scenarios/base-electricity-supply-impact/v3/suite.json) applies −25% to 60 TWh/year in Europe excluding Russia and +25% to 250 TWh/year in Asia. With local coefficient 0.4, prices become 86 and −35 USD/MWh. The Americas, Africa and Russia stay at 50, 45 and 33. The changes end on the second day. A negative electricity price is permitted; that domain must not be copied to Brent.

The [oil chain](../../services/review-agent/scenarios/base-oil-supply-impact/v4/suite.json) requires a supply ratio of 0.01–100 and elasticity of 0.1–10. The [timber fixture](../../services/review-agent/scenarios/base-timber-price/v2/suite.json) illustrates separate bounds for an initial mark and its relative change.

From the repository root, against a **provisioned test environment** with the corresponding exact versions admitted:

```bash
docker compose -f compose.yaml --profile workflow-example run --rm --no-deps base-coffee-demo
docker compose -f compose.yaml --profile workflow-example run --rm --no-deps base-coffee-demo .venv/bin/python /app/base_coffee_demo.py --scenario hormuz
docker compose -f compose.yaml --profile workflow-example run --rm --no-deps base-coffee-demo .venv/bin/python /app/hormuz_report.py
```

The first two clients exercise single-branch `Run`. The Hormuz chain checks Brent, demand and portfolio value on five dates. The [report example](../../services/simulation-service/examples/hormuz_report.py) compares an open strait with a closure from February 27 through March 1 on a common synthetic snapshot. It uses separate branch IDs, checks the shortfall and 13 contributions, and saves a comparison report. These clients do not prepare historical provider data.
