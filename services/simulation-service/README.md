# Simulation Service

The service owns run execution, comparison and storage. It calls a separate [Engine](../simulation-engine/GUIDE.md) over gRPC and uses [Risk](../risk/README.md) as a Python library. See the [Gateway protocol](../api-gateway/README.md) for client behavior and [report interpretation](../../docs/model.md) for the numerical definitions.

## Run lifecycle

```mermaid
stateDiagram-v2
    [*] --> queued: SubmitRun
    queued --> preparing: claim lease
    preparing --> executing: plan ready
    preparing --> queued: defer or retry
    executing --> queued: retry
    preparing --> blocked: unmet prerequisite
    executing --> blocked: missing input
    preparing --> failed: technical failure
    executing --> failed: technical failure
    executing --> complete: commit full report
    executing --> partial: commit scoped report
```

This is the normal portfolio path. An expired active lease can also be reclaimed directly into `preparing`, or marked failed when the attempt limit is exhausted. A scoped calculation need not run a portfolio simulation.

[RunJobs and Workers](src/t_simulation_service/run_jobs.py) use PostgreSQL rather than a separate message broker. The queue and `run_reports` share the same database:

- Submission inserts a `scenario_jobs` row keyed by run UUID. A conflicting UUID triggers a comparison with the saved selection. An identical retry reads the job; different input conflicts. Accepted recommendations include the server's copy of the hypothesis.
- Workers claim one eligible row using `FOR UPDATE SKIP LOCKED`. Separate `ready` and `agent` lanes keep long planning tasks from occupying all ready workers. Classification is a routing hint, not authorization. A ready job can move to the agent lane.
- Each claim has a fresh lease UUID and an expiry. Updates check ownership, expiry and active state. A worker that loses the lease cannot publish a stale result. Normal transient failures allow two attempts; pending market recovery has a separate limit of 30 and a five-second requeue delay.
- Success updates the job and inserts the deterministic protobuf in **one transaction**. This prevents a committed successful job without its report. It does not imply exactly-once execution of upstream RPCs. `blocked` describes an unmet scenario requirement; `failed` describes a technical failure. Neither represents a zero-valued result.

## Comparison boundary

The [server](src/t_simulation_service/server.py) exposes several paths. `SimulationService.Run` executes a single supplied branch and may return `worst_loss_from_initial`; it does not persist a comparison. `ScenarioRunner.RunScenario` is synchronous. `SubmitRun` and `GetRun` expose the durable workflow. Both user paths call `ScenarioPlanner.BuildScenario` with the run identity. Direct `ComparisonService.RunComparison` requires developer-approved modules.

For a market-backed portfolio plan:

1. Check the selection, portfolio digest and generated module qualifications. Resolve exact references through Registry. Run-scoped versions are only eligible for their originating workflow.
2. Compile both specifications. Match aliases, datasets, units and lags. Request a shared snapshot from Market Data and verify its digest. If baseline values change the documents, recompile and reject changed requirements. Direct clients may instead supply `base.snapshot_json`.
3. Execute base and stress sequentially on the same snapshot bytes. [Result delivery](src/t_simulation_service/result_delivery.py) checks date grids, module references and position reconciliation. Eligible plans also produce a [decision comparison](src/t_simulation_service/decision.py). Historical risk can require a separate evidence snapshot.
4. Store the full `RunReport`, including both branches for portfolio comparisons. The public summary does not expose the original recommendation JSON. The saved context retains its bytes for applicable Discovery runs. Database failure prevents a successful saved-report response.

The internal [ReportStore](src/t_simulation_service/report_store.py) uses the workflow UUID, not a branch ID. `SaveReport` returns `created=false` for an identical repeat and `ALREADY_EXISTS` for different content under that UUID. `GetReport` distinguishes invalid and unknown IDs. The Gateway uses `GetSavedReport` for client-facing reads. See the [protobuf definitions](../../proto/result_delivery/v1/report.proto).

## Operations

Follow the [root setup](../../README.md#configure-a-local-service-stack). Compose supplies `POSTGRES_PASSWORD` from `RUN_RESULTS_DB_PASSWORD`; changing `.env` does not rotate a password in an initialized `run-results-data` volume. Direct runs also need `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, the relevant RPC credentials and `proto` on `PYTHONPATH`. Deploy compatible planner and runner contracts together.

From the repository root, against a running base Compose project:

```bash
docker compose -f compose.yaml --profile simulation exec -T simulation-service .venv/bin/python -m t_simulation_service.job_summary
```

This read-only summary groups terminal asynchronous jobs by state and code, without hypotheses or IDs. It excludes intermediate attempts, synchronous runs and requests rejected before enqueueing. `scenario_agent_unavailable` can also mean a dependency failed.

For a separately provisioned Hormuz example, use the `workflow-example` profile's `base-coffee-demo` client with `/app/hormuz_report.py`, then pass `--get` and the returned `context.runId` to read it again. This requires existing data and admissions, unlike the [fixture smoke test](../../scripts/test_release_smoke.py).
