# Simulation Engine

`simulate(specification_yaml, snapshot_json)` accepts two byte strings and computes one daily trajectory. It does not fetch data, call Registry or execute Python supplied by a module. Start with the [runnable example](../../README.md#try-the-calculation-engine).

## From a module to a trajectory

A module describes a calculation, while a scenario supplies the calendar, drivers and field contracts. This illustrative module stops oil transit when a Boolean driver is active and otherwise uses the observation immediately before the simulation starts:

```yaml
schema_version: '1'
id: hormuz_transit_example
version: 1
definition:
  inputs:
    hormuz_flow:
      dataset: eia.hormuz_oil_flow
      kind: number
      unit: million_bbl/day
  outputs:
    transit_flow:
      op: if
      args:
        - {op: current, name: closure_active}
        - {op: literal, value: 0, unit: million_bbl/day}
        - {op: observed, name: hormuz_flow, days: 1}
```

This is a module document, not a standalone simulation. [Registry](../../proto/module_registry/v1/registry.proto) stores the full YAML bytes. The caller resolves the exact ID, version and SHA-256 and inserts only `definition` under `modules.hormuz_transit_example`. Declare `closure_active` as a Boolean driver, `transit_flow` as a numeric field in `million_bbl/day`, and `hormuz_flow` under `observed` with the matching snapshot series. See the [Hormuz fixture guide](../review-agent/scenarios/HORMUZ.en.md).

A definition may declare historical `inputs` and constant `parameters`. It needs an `outputs` formula or a `contributions` entry. An output produces a field; contributions change a shared field through a scenario-defined reducer. `param` reads a declared parameter.

| Reference | Time basis |
| --- | --- |
| `current` | Value on the current simulation day; creates a same-day dependency |
| `lag`, `days: 1` | Previous simulation day, or the supplied initial history at the boundary |
| `observed`, `days: 1` | Day before the **start** of the simulation, not yesterday relative to the moving clock |

## Execution rules

1. [Document parsing](src/simulation_engine/documents.py) and [contracts](src/simulation_engine/contracts.py) validate structure. [Expression compilation](src/simulation_engine/expressions.py) restricts operations and checks types and units. The [compiler](src/simulation_engine/compiler.py) orders same-day dependencies topologically. A same-day cycle is invalid; a lag can express feedback across days.
2. The [runner](src/simulation_engine/runner.py) checks work limits and binds the supplied snapshot. Its cutoff cannot exceed start-day midnight in the declared offset. Observation dates must precede the start and publication times must not exceed the cutoff. Missing required observations are not replaced with zero.
3. Evaluate the ordered fields for each calendar day. Session-only fields carry their previous values on dates outside the supplied sessions. The caller supplies the calendar; a list of weekdays is not an exchange calendar.
4. A reducer starts with its baseline or previous value. Relative effects use the **same** nonnegative base and fractions in `[0, 1]`; absolute effects add signed amounts. The runner sums the base and changes with `math.fsum`. For a base of 100, two 10% decreases and an absolute increase of 5 give **85**, not 86. This is covered by [the daily reduction test](tests/test_engine.py).

For explicit sums, `fsum` accepts 2–32 compatible terms and reduces cancellation error. Numeric domain checks do not make binary floating point exact. Units can catch adding a percentage to RUB but cannot tell whether two RUB entries double-count a cash flow.

## Least-squares operation

`_fit` intersects target and feature dates, enforces exact alignment when requested and checks the minimum sample count. It fits an intercept and feature coefficients with `numpy.linalg.lstsq` on at most 20,000 matched rows. Rank deficiency, non-finite coefficients or a smallest singular value at most `1e-12` times the largest invalidate the fit. Training may include completed simulation days; the result records observed and simulated sample counts separately. This is not a causal identification or out-of-sample validation procedure.

## RPC and tests

[CompilePlan](../../proto/engine_rpc/v1/engine.proto) returns the specification, digest and data requirements. `ExecutePlan` verifies the digest and recompiles from the specification. This costs another compilation but avoids a process-local plan cache or serialization of Python objects. [Simulation Service](../simulation-service/README.md) coordinates the branches. Compose keeps the Engine internal and uses `ENGINE_SERVICE_TOKEN`.

From the repository root, include the RPC extra for the full suite:

```bash
uv run --project services/simulation-engine --locked --extra rpc python -m pytest -q services/simulation-engine/tests
```
