# Module Builder

[Scenario Agent](../scenario-agent/README.md) calls [`module_builder.v1.ModuleBuilder/Build`](../../proto/module_builder/v1/builder.proto) when a plan needs a new implementation. The result is a Registry reference to a **draft**, not permission to execute it.

## Example task

```json
{
  "origin_run_id": "29c62e46-a343-4a38-899a-e8cfea94fa31",
  "module_id": "hormuz_transit",
  "version": 1,
  "requirements": "The closed driver is Boolean. When closed, set transit_flow to zero. Otherwise use flow from eia.hormuz_oil_flow one day before the start. Both flow and transit_flow are numeric in million_bbl/day.",
  "outputs": ["transit_flow"],
  "contributions": [],
  "scope": {
    "fields": ["closed", "transit_flow"],
    "observed": {"flow": {"dataset": "eia.hormuz_oil_flow", "kind": "number", "unit": "million_bbl/day"}}
  }
}
```

This illustrates request structure, not an admitted role. The caller assigns ID and version and names at least one output or contribution. Requirements specify semantics and units. `scope` restricts references to named fields and observation bindings. Older direct clients can omit scope; they do not get these additional checks.

## Generation and validation

1. The [model client](src/t_module_builder/gateway.py) sends the task, Engine DSL schema and [oil supply example](../module-registry/modules/base/oil_supply.v1.yaml) through the LLM Gateway's chat completions endpoint. The expected JSON object contains `module_yaml`.
2. The [server](src/t_module_builder/server.py) parses the document with `read_module` and checks ID, version, outputs and contributions. With scope present it rejects undeclared fields and mismatched observations, including regression training inputs. It can retry generation once after validation feedback.
3. Builder registers the bytes against the originating run, checks the returned digest and returns `ModuleRef`. An occupied version can return `ALREADY_EXISTS`; repeating generation is not guaranteed to reproduce the same bytes.

A new draft is `UNVERIFIED`. The independent review path selects applicable checks and evaluates the candidate. A later rebuild after a recorded review rejection is a **separate** operation with a new version. Expressibility in the DSL does not establish historical input availability or economic validity.

## Configuration and checks

Use the [root template](../../.env.example). Set distinct `BUILDER_WORKFLOW_TOKEN` and `REGISTRY_BUILDER_TOKEN` values (at least 32 alphanumeric characters each), the Registry database settings and `BUILDER_MODEL`. In Codex mode match the [LLM Gateway](../llm-gateway/README.md) model. On a configured system, run `docker compose -f compose.yaml --profile builder up --build module-builder` from the root. The internal endpoint is `module-builder:50051`; callers supply bearer metadata and a deadline allowing for generation and retry.

Run `uv run --locked pytest -q` from `services/module-builder`. The local gRPC tests substitute model and Registry responses. Engine execution of test bytes checks open and closed days and a missing series; it does not exercise a live model provider.
