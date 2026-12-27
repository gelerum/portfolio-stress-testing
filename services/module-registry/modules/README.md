# Calculation module library

The [catalog](catalog.json) lists local versions, SHA-256 digests, data requirements, scenario fields and required checks. The [YAML library](base/REFERENCE.md) includes oil supply and demand, Brent repricing, asset responses and portfolio valuation. [Hormuz](../../review-agent/scenarios/HORMUZ.en.md) is a scenario and fixture set, not a separate module namespace. The latest file in Git is not necessarily the version used by a run.

## Admission and reuse

```mermaid
flowchart TD
    F[Local YAML or Builder draft] -->|Register exact bytes| U[UNVERIFIED]
    U --> T[Required executable checks]
    T -->|Pass| S[Semantic review]
    T -->|Fail| X[Failed review]
    S -->|Fail| X
    S -->|Pass recorded| A[AUTO_VERIFIED]
    A -->|Originating run only| O[Resolve exact reference]
    A -->|Explicit approval of passed review| D[DEVELOPER_APPROVED]
    D -->|Reusable| O
```

This shows a new candidate's successful and unsuccessful review paths. A failed review is a record, not a mutable version status. [Registry storage](../src/t_module_registry/store.py) derives admission from saved reviews and approvals. An edit requires a new version. The caller must supply the exact ID, version and digest. Publishing a file, exporting a catalog or generating a draft does not grant approval.

The [event catalog](../../review-agent/scenarios/event-catalog.json) maps scenarios through influence channels and roles to implementations. [Selection](../../review-agent/scenario_catalog.py) requires at least two distinct executable events for a role. The [review policy](../../review-agent/scenarios/review-policy.json) identifies required component suites. `required_suites` lists versioned checks; `parameterized_component_review` indicates additional contract-derived tests. A policy entry is not a recorded passing verdict.

## Conditional examples

| Module | Inputs and calculation | Boundary |
| --- | --- | --- |
| [Political risk discount](base/political_risk_discount.v1.yaml) | One-year RUB cash flow divided by one plus the baseline rate plus the assumed premium change. Rates are fractions. | Does not estimate the premium or price an issuer. |
| [Insured tanker transit](base/insured_tanker_transit.v1.yaml) | On an open route, remaining tanker flow is `Q × (1 − f × c)` in million barrels/day. `f` is the affected volume share and `c` the cancellation share **within** that group after replacement insurance. | Does not model insurance pricing, global supply, Brent or portfolio P&L. |
| [Oil sales revenue](base/oil_sales_revenue.v1.yaml) | Period sales volume in barrels × retained share × realized USD/barrel. | Revenue, not profit, logistics or market price. |

To regenerate the catalog from `services/review-agent`, run `PYTHONPATH=../../proto uv run --locked python export_catalog.py`. This writes catalog data. The [library client](../../../examples/local_library.py) performs separate operations against Registry and Review Agent.
