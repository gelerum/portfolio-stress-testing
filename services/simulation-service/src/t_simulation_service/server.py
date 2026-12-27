"""Internal Scenario Agent endpoint. The Engine itself receives only bytes."""

import hashlib
import hmac
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from uuid import UUID, uuid4

import grpc
from calculate_risk import calculate_risk
from simulation_engine import SimulationError
from simulation_engine.documents import MAX_SNAPSHOT_BYTES, MAX_YAML_BYTES, _read_yaml, read_module

from . import report_store, run_jobs
from .decision import compare_decisions, historical_var
from .target_allocation import load_profile
from .result_delivery import (
    MAX_REPORT_BYTES,
    compare_branches,
    compare_issuer_interest,
    compare_tanker_flow,
    validate_issuer_drivers,
    validate_tanker_inputs,
)

LOG = logging.getLogger(__name__)

registry_pb, registry_rpc = grpc.protos_and_services("module_registry/v1/registry.proto")
engine_pb, engine_rpc = grpc.protos_and_services("engine_rpc/v1/engine.proto")
pb, rpc = grpc.protos_and_services("simulation_service/v1/simulation.proto")
report_pb, report_rpc = grpc.protos_and_services("result_delivery/v1/report.proto")
market_pb, market_rpc = grpc.protos_and_services("market_data/v1/market.proto")
scenario_pb, scenario_rpc = grpc.protos_and_services("scenario_agent/v1/scenario.proto")
MARKET_LIMIT = 9 * 1024 * 1024
MAX_REQUEST = 9 * 1024 * 1024
MAX_RESPONSE = 16 * 1024 * 1024
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", re.ASCII)
TOKEN = re.compile(r"[A-Za-z0-9]{32,}", re.ASCII)


def _bearer(token):
    if not token or not TOKEN.fullmatch(token):
        raise ValueError("configure an ASCII alphanumeric token of at least 32 characters")
    return f"Bearer {token}"


def _ref_key(ref):
    return ref.id, ref.version, ref.sha256


class SimulationService(rpc.SimulationServiceServicer, report_rpc.ComparisonServiceServicer,
                        scenario_rpc.ScenarioRunnerServicer):
    def __init__(self, registry, engine, agent_token, coordinator_token, engine_token, store=None,
                 *, market=None, market_token=None, planner=None, plan_token=None, gateway_token=None):
        tokens = [t for t in (agent_token, coordinator_token, engine_token, market_token, plan_token, gateway_token)
                  if t is not None]
        if len(set(tokens)) != len(tokens):
            raise ValueError("Simulation Service capabilities must differ")
        self.planner = planner
        path = os.getenv('SIMULATION_TARGET_PROFILE_PATH')
        self.target_profile = load_profile(path) if path else None
        if planner is not None:
            self.plan_metadata = (("authorization", _bearer(plan_token)),)
            self.gateway_auth = _bearer(gateway_token).encode("ascii")
        self.registry = registry
        self.engine = engine
        self.agent_auth = _bearer(agent_token).encode("ascii")
        self.registry_metadata = (("authorization", _bearer(coordinator_token)),)
        self.engine_metadata = (("authorization", _bearer(engine_token)),)
        self.market = market
        if market is not None:
            if not market_token or market_token in (agent_token, coordinator_token, engine_token):
                raise ValueError("a distinct Market Data snapshot capability is required")
            self.market_metadata = (("authorization", _bearer(market_token)),)
        self.reports = report_store.ReportService(store, self.authorize) if store is not None else None
        self.jobs = run_jobs.RunJobs(store) if isinstance(store, report_store.ReportStore) else None

    def _engine_call(self, method, request, context):
        remaining = context.time_remaining()
        if remaining is not None and remaining <= 0:
            context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "run deadline exceeded")
        try:
            return method(request, metadata=self.engine_metadata,
                          timeout=min(30, remaining) if remaining is not None else 30)
        except grpc.RpcError as exc:
            if exc.code() == grpc.StatusCode.INVALID_ARGUMENT:
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, exc.details() or "invalid Engine input")
            if exc.code() == grpc.StatusCode.DEADLINE_EXCEEDED:
                context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "Engine deadline exceeded")
            if exc.code() == grpc.StatusCode.RESOURCE_EXHAUSTED:
                context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "Engine result exceeds RPC limit")
            context.abort(grpc.StatusCode.UNAVAILABLE, "Simulation Engine unavailable")

    def _resolve(self, ref, run_id, context, *, approved_only=False):
        remaining = context.time_remaining()
        if remaining is not None and remaining <= 0:
            context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "run deadline exceeded")
        try:
            resolved = self.registry.Resolve(
                registry_pb.ResolveRequest(ref=ref, run_id=run_id),
                metadata=self.registry_metadata,
                timeout=min(3, remaining) if remaining is not None else 3,
            )
        except grpc.RpcError as exc:
            if exc.code() in (grpc.StatusCode.NOT_FOUND, grpc.StatusCode.FAILED_PRECONDITION):
                context.abort(grpc.StatusCode.FAILED_PRECONDITION, f"module {ref.id} unavailable for this run")
            context.abort(grpc.StatusCode.UNAVAILABLE, "cannot resolve modules from Registry")
        permitted = resolved.status == registry_pb.DEVELOPER_APPROVED or (
            not approved_only and resolved.status == registry_pb.AUTO_VERIFIED
        )
        if not permitted:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, f"module {ref.id} is not admitted for this run")
        if resolved.ref != ref or hashlib.sha256(resolved.yaml).digest() != ref.sha256:
            context.abort(grpc.StatusCode.INTERNAL, "Registry returned a different module")
        try:
            document = read_module(resolved.yaml)
        except SimulationError:
            context.abort(grpc.StatusCode.INTERNAL, "Registry returned an invalid module")
        if (document.id, document.version) != (ref.id, ref.version):
            context.abort(grpc.StatusCode.INTERNAL, "Registry returned a mismatched module document")
        return document.definition.model_dump(mode="json", exclude_unset=True)

    def authorize(self, context):
        self._authorize(context, self.agent_auth)

    @staticmethod
    def _authorize(context, expected):
        auth = [value for key, value in context.invocation_metadata() if key == "authorization"]
        if (
            len(auth) != 1
            or not auth[0].isascii()
            or not hmac.compare_digest(auth[0].encode("ascii"), expected)
        ):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Simulation Service capability required")

    def Run(self, request, context):
        return self._run(request, context)

    def _run(self, request, context):
        self.authorize(context)
        scenario, run_id = self._assemble(request, context)
        compiled = self._compile(scenario, context)
        return self._execute(scenario, run_id, compiled, request.snapshot_json, context)

    def _assemble(self, request, context, *, approved_only=False, definitions=None, generated=frozenset()):
        if request.ByteSize() > MAX_REQUEST:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "simulation request exceeds RPC limit")
        try:
            run_id = str(UUID(request.run_id))
        except ValueError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "run_id must be a UUID")
        names = {ref.id for ref in request.modules}
        if not 1 <= len(request.modules) <= 128 or len(names) != len(request.modules):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected 1..128 distinct module IDs")
        for ref in request.modules:
            if not NAME.fullmatch(ref.id) or not 1 <= ref.version <= 2_147_483_647 or len(ref.sha256) != 32:
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected exact module id, version and SHA-256")
        try:
            scenario = _read_yaml(request.scenario_yaml, "scenario")
        except SimulationError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, f"{exc.code}: {exc.location}")
        if not isinstance(scenario, dict) or "modules" in scenario:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "scenario must be a mapping without modules")
        scenario["modules"] = {}
        # Bound the assembled document before resolving/retaining more definitions.
        size = len(json.dumps(scenario, ensure_ascii=False, separators=(",", ":")).encode())
        for ref in request.modules:
            if not context.is_active():
                context.abort(grpc.StatusCode.CANCELLED, "run ended during resolution")
            definition = (self._resolve(ref, run_id, context,
                                        approved_only=approved_only and _ref_key(ref) not in generated)
                          if definitions is None else definitions[ref.id])
            scenario["modules"][ref.id] = definition
            size += len(json.dumps({ref.id: definition}, ensure_ascii=False, separators=(",", ":")).encode()) - 1
            if size > MAX_YAML_BYTES:
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "assembled specification exceeds Engine limit")
        return scenario, run_id

    def _compile(self, scenario, context):
        if not context.is_active():
            context.abort(grpc.StatusCode.CANCELLED, "run ended before compilation")
        try:
            spec = json.dumps(scenario, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
            compiled = self._engine_call(self.engine.CompilePlan,
                                         engine_pb.CompilePlanRequest(specification_yaml=spec), context)
            if (compiled.plan.specification_yaml != spec
                    or compiled.plan.sha256 != hashlib.sha256(spec).digest()):
                context.abort(grpc.StatusCode.INTERNAL, "Engine returned a different plan")
            return compiled
        except ValueError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "scenario cannot be encoded")

    def _execute(self, scenario, run_id, compiled, snapshot, context):
        if not 0 < len(snapshot) <= MAX_SNAPSHOT_BYTES:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected a prepared snapshot within Engine limits")
        result = self._engine_call(self.engine.ExecutePlan, engine_pb.ExecutePlanRequest(
            plan=compiled.plan, snapshot_json=snapshot), context)
        if (result.specification_sha256 != compiled.plan.sha256.hex()
                or result.snapshot_sha256 != hashlib.sha256(snapshot).hexdigest()):
            context.abort(grpc.StatusCode.INTERNAL, "Engine returned mismatched input digests")
        response = pb.RunResult(
            run_id=run_id,
            specification_sha256=result.specification_sha256,
            snapshot_sha256=result.snapshot_sha256,
        )
        for record in result.days:
            day = response.days.add(day=record.day)
            for name, value in record.values.items():
                if value.WhichOneof("value") == "boolean":
                    day.values[name].boolean = value.boolean
                elif value.WhichOneof("value") == "number":
                    day.values[name].number = value.number
                else:
                    context.abort(grpc.StatusCode.INTERNAL, "Engine returned an empty value")
        starting = scenario.get("initial", {}).get("portfolio_rub")
        valuations = [day.values["portfolio_rub"].number for day in result.days
                      if "portfolio_rub" in day.values and day.values["portfolio_rub"].WhichOneof("value") == "number"]
        if isinstance(starting, list) and len(starting) == 1 and len(valuations) == len(result.days):
            try:
                response.worst_loss_from_initial = calculate_risk(starting[0], valuations)
            except (TypeError, ValueError):
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid portfolio risk inputs")
        if response.ByteSize() > MAX_RESPONSE:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "simulation result exceeds RPC limit")
        return response

    def _decision_var(self, decision, report, context):
        cutoff = date.fromisoformat(decision.mark_date)
        bindings = {pos.ticker: market_pb.Binding(dataset=f'moex.close.{pos.ticker}', unit='RUB/share')
                    for pos in decision.execution.positions}
        query = market_pb.SnapshotRequest(history_start=(cutoff - timedelta(days=365)).isoformat(),
            simulation_start=(cutoff + timedelta(days=1)).isoformat(), observation_as_of=cutoff.isoformat(),
            bindings=bindings)
        remaining = context.time_remaining()
        if not context.is_active() or (remaining is not None and remaining <= 1):
            return
        try:
            evidence = self.market.PrepareSnapshot(query, metadata=self.market_metadata,
                timeout=min(5, remaining - 1) if remaining is not None else 5)
            if len(evidence.snapshot_json) > MAX_SNAPSHOT_BYTES or evidence.baselines:
                raise ValueError('invalid risk snapshot')
            decision.historical_risk.CopyFrom(historical_var(evidence.snapshot_json, decision))
            report.limitations.append('VaR 95% на 5 сессий: перекрывающиеся окна из общих закрытий по будням; '
                'цены закрытия без поправок на корпоративные действия, состав фиксирован, остаток денег не меняется. '
                'VaR после сделки не включает её разовую комиссию.')
        except (grpc.RpcError, ValueError, KeyError, TypeError, ArithmeticError, RecursionError):
            report.limitations.append('VaR не рассчитан: нет достаточной проверенной синхронной истории закрытий для пяти сессий.')

    def _market_inputs(self, inputs, scenarios, compiled, context):
        if self.market is None:
            context.abort(grpc.StatusCode.UNAVAILABLE, "Market Data unavailable")
        try:
            start = date.fromisoformat(scenarios[0]["timeline"]["start"])
            if scenarios[0]["timeline"] != scenarios[1]["timeline"]:
                raise ValueError("expected one comparison timeline")
            requirements = compiled[0].requirements
            if requirements != compiled[1].requirements or {r.alias for r in requirements} != set(inputs.bindings):
                raise ValueError("branch observation requirements do not match configured bindings")
            if bool(inputs.observation_as_of) != bool(inputs.expected_snapshot_sha256) or (
                    inputs.expected_snapshot_sha256 and len(inputs.expected_snapshot_sha256) != 32):
                raise ValueError("planned market cutoff and SHA-256 must be supplied together")
            query = market_pb.SnapshotRequest(history_start=inputs.history_start, simulation_start=start.isoformat(),
                                              observation_as_of=inputs.observation_as_of)
            for requirement in requirements:
                binding = inputs.bindings[requirement.alias]
                if (requirement.dataset and requirement.dataset != binding.dataset) or requirement.unit != binding.unit:
                    raise ValueError(f"binding differs from compiled requirement: {requirement.alias}")
                query.bindings[requirement.alias].CopyFrom(binding)
                lags = sorted(set(requirement.lags) | set(binding.lags))
                query.bindings[requirement.alias].ClearField("lags")
                query.bindings[requirement.alias].lags.extend(lags)
            targets = set()
            for key, spec in inputs.baselines.items():
                selected = [(section, field) for section in ("drivers", "initial") for field in getattr(spec, section)]
                if not spec.max_age_days or not selected:
                    raise ValueError(f"missing baseline targets or maximum age: {key}")
                for section, field in selected:
                    if (section, field) in targets or field.startswith("quantity_"):
                        raise ValueError(f"conflicting baseline target: {field}")
                    targets.add((section, field))
                    left, right = (doc[section][field] for doc in scenarios)
                    if (left != right or (section == "drivers" and left.get("periods"))
                            or (section == "initial" and len(left) != 1)
                            or any(doc["fields"][field].get("unit") != spec.binding.unit for doc in scenarios)):
                        raise ValueError(f"invalid baseline target: {field}")
                query.baselines[key].CopyFrom(spec.binding)
        except (KeyError, ValueError, TypeError) as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, f"invalid market configuration: {exc}")
        remaining = context.time_remaining()
        if not context.is_active() or (remaining is not None and remaining <= 0):
            context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "run ended before market snapshot")
        try:
            result = self.market.PrepareSnapshot(query, metadata=self.market_metadata,
                                                 timeout=min(30, remaining) if remaining is not None else 30)
        except grpc.RpcError as exc:
            code = exc.code()
            if code not in (grpc.StatusCode.INVALID_ARGUMENT, grpc.StatusCode.FAILED_PRECONDITION,
                            grpc.StatusCode.RESOURCE_EXHAUSTED, grpc.StatusCode.DEADLINE_EXCEEDED):
                code = grpc.StatusCode.UNAVAILABLE
            context.abort(code, "market snapshot unavailable")
        if inputs.expected_snapshot_sha256 and not hmac.compare_digest(
                hashlib.sha256(result.snapshot_json).digest(), inputs.expected_snapshot_sha256):
            context.abort(grpc.StatusCode.UNAVAILABLE, "market inputs changed since planning")
        if set(result.baselines) != set(inputs.baselines):
            context.abort(grpc.StatusCode.INTERNAL, "Market Data returned unexpected baselines")
        assumptions, decision_marks = [], {}
        for key, value in sorted(result.baselines.items()):
            spec = inputs.baselines[key]
            try:
                baseline_day = date.fromisoformat(value.day)
            except ValueError:
                context.abort(grpc.StatusCode.INTERNAL, "Market Data returned an invalid baseline date")
            if not 1 <= (start - baseline_day).days <= spec.max_age_days:
                context.abort(grpc.StatusCode.FAILED_PRECONDITION, f"baseline outside the allowed window: {key}")
            if value.dataset != spec.binding.dataset:
                context.abort(grpc.StatusCode.INTERNAL, "Market Data returned a different baseline dataset")
            for doc in scenarios:
                for field in spec.drivers:
                    doc["drivers"][field]["default"] = value.value
                for field in spec.initial:
                    doc["initial"][field] = [value.value]
            for field in spec.initial:
                if field.startswith("asset_price_") and value.dataset == f"moex.close.{field[12:]}":
                    decision_marks[field] = value.day
            assumptions.append(f"{key}: {value.dataset} ({value.day}); {value.source}")
        return result.snapshot_json, assumptions, decision_marks

    @staticmethod
    def _validate_selection(request, context):
        if (len(request.portfolio_sha256) != 32 or not 0 < len(request.portfolio_snapshot_id) <= 128
                or bool(request.scenario_id) == bool(request.custom_description)
                or len(request.scenario_id) > 128 or len(request.custom_description) > 1000
                or len(request.recommendation_json) > 16 * 1024
                or (request.recommendation_json and request.scenario_id != 'rec-' + hashlib.sha256(
                    request.portfolio_sha256 + request.recommendation_json).hexdigest())):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid scenario selection")
        if request.end_date:
            try:
                valid_date = date.fromisoformat(request.end_date).isoformat() == request.end_date
            except ValueError:
                valid_date = False
            if not valid_date or request.custom_description or request.scenario_id.startswith('rec-'):
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, 'scenario_horizon_unavailable')

    @staticmethod
    def _job_status(row, context):
        if row is None:
            context.abort(grpc.StatusCode.NOT_FOUND, "run not found")
        run_id, state, code, detail, attempt, lane = row
        return scenario_pb.RunStatus(run_id=str(run_id), state=state, code=code, detail=detail,
                                     attempt=attempt, lane=lane)

    def SubmitRun(self, request, context):
        self._authorize(context, self.gateway_auth)
        self._validate_selection(request.selection, context)
        run_id = report_store.ReportService.run_id(request.idempotency_key, context)
        if self.jobs is None:
            context.abort(grpc.StatusCode.UNAVAILABLE, "run queue unavailable")
        try:
            row = self.jobs.submit(run_id, request.selection, scenario_pb.RunScenarioRequest)
        except run_jobs.SelectionConflict:
            context.abort(grpc.StatusCode.ALREADY_EXISTS, "idempotency key belongs to a different selection")
        except report_store.psycopg.Error:
            LOG.exception("Unable to enqueue run")
            context.abort(grpc.StatusCode.UNAVAILABLE, "run queue unavailable")
        return self._job_status(row, context)

    def GetRun(self, request, context):
        self._authorize(context, self.gateway_auth)
        run_id = report_store.ReportService.run_id(request.run_id, context)
        if len(request.portfolio_sha256) != 32:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "portfolio SHA-256 required")
        if self.jobs is None:
            context.abort(grpc.StatusCode.UNAVAILABLE, "run queue unavailable")
        try:
            row = self.jobs.status(run_id, request.portfolio_sha256)
        except report_store.psycopg.Error:
            LOG.exception("Unable to read run status")
            context.abort(grpc.StatusCode.UNAVAILABLE, "run queue unavailable")
        return self._job_status(row, context)

    def RunScenario(self, request, context):
        self._authorize(context, self.gateway_auth)
        self._validate_selection(request, context)
        return self._run_scenario(request, str(uuid4()), context)

    def _run_scenario(self, request, run_id, context):
        if self.reports is None:
            context.abort(grpc.StatusCode.UNAVAILABLE, "run results database unavailable")
        remaining = context.time_remaining()
        if not context.is_active() or (remaining is not None and remaining <= 0):
            context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "run ended before planning")
        job = isinstance(context, run_jobs.JobContext)
        try:
            prepared = self.planner.BuildScenario(report_pb.BuildScenarioRequest(selection=request, run_id=run_id,
                ready_only=job and context.lane == 'ready'),
                metadata=self.plan_metadata, timeout=min(535, remaining) if remaining is not None else 535)
        except grpc.RpcError as exc:
            code = exc.code()
            if code not in (grpc.StatusCode.NOT_FOUND, grpc.StatusCode.FAILED_PRECONDITION,
                            grpc.StatusCode.INVALID_ARGUMENT, grpc.StatusCode.DEADLINE_EXCEEDED):
                code = grpc.StatusCode.UNAVAILABLE
            detail = exc.details()
            public_codes = {grpc.StatusCode.FAILED_PRECONDITION: {
                "module_review_failed", "recommendation_plan_unavailable", "portfolio_snapshot_changed",
                "module_preparation_required",
            }, grpc.StatusCode.INVALID_ARGUMENT: {"scenario_horizon_unavailable"},
                grpc.StatusCode.UNAVAILABLE: {"market_data_recovery_pending", "market_data_recovery_failed",
                                              "module_preparation_rate_limited"}}
            if request.custom_description:
                public_codes.update({grpc.StatusCode.INVALID_ARGUMENT: {
                    "custom_needs_parameters", "custom_shock_out_of_range", "custom_model_unavailable",
                }, grpc.StatusCode.NOT_FOUND: {"custom_template_unavailable"}})
            public_gap = (code == grpc.StatusCode.FAILED_PRECONDITION and detail.startswith("planning_gap:")
                          and 0 < len(detail.removeprefix("planning_gap:")) <= 1500)
            context.abort(code, detail if public_gap or detail in public_codes.get(code, ()) else "scenario planning failed")
        expected_id = f"custom-{run_id}" if request.custom_description else request.scenario_id
        plan = prepared.comparison
        if (prepared.HasField("non_portfolio_plan") or any(plan.context.HasField(field)
                for field in ("stated_transfers", "gas_capacity", "tanker_sensitivity"))):
            return self._nonportfolio_report(request, run_id, prepared, context)
        generated = frozenset(_ref_key(item.ref) for item in prepared.generated)
        if (len(generated) != len(prepared.generated) or not generated <= {_ref_key(ref) for ref in plan.base.modules}
                or any(not item.review_id for item in prepared.generated)
                or plan.context.generated_modules
                or plan.context.run_id != run_id or plan.base.run_id != run_id
                or plan.HasField("market_inputs") == plan.context.HasField("tanker_flow")
                or (plan.context.HasField("tanker_flow") and (
                    not request.custom_description or plan.context.selection_reason != request.custom_description))
                or plan.context.scenario_id != expected_id
                or plan.context.selected_recommendation_json != request.recommendation_json
                or plan.context.portfolio_snapshot_id != request.portfolio_snapshot_id):
            context.abort(grpc.StatusCode.INTERNAL, "Scenario Agent returned a different plan")
        if request.end_date:
            try:
                horizons = {json.loads(doc)['timeline']['end']
                            for doc in (plan.base.scenario_yaml, plan.stress_scenario_yaml)}
            except (ValueError, KeyError, TypeError, RecursionError):
                horizons = set()
            if horizons != {request.end_date}:
                context.abort(grpc.StatusCode.INTERNAL, "Scenario Agent returned a different horizon")
        plan.context.generated_modules.extend(prepared.generated)
        plan.context.portfolio_sha256 = request.portfolio_sha256
        if job:
            context.executing()
        return self._compare(plan, context, generated=generated, use_target_profile=True)

    def _nonportfolio_report(self, request, run_id, prepared, context):
        plan = prepared.comparison
        scope = plan.context
        # Translate legacy inputs for rolling deploys, but never accept both shapes.
        try:
            inputs = self._nonportfolio_inputs(prepared)
        except ValueError:
            context.abort(grpc.StatusCode.INTERNAL, "Scenario Agent returned invalid input provenance")
        transfers = inputs.HasField("stated_transfers")
        gas = inputs.HasField("gas_capacity")
        sweep = inputs.HasField("tanker_sensitivity")
        typed_outcome = prepared.non_portfolio_plan.WhichOneof("requested_outcome")
        cost = typed_outcome == "fixed_base_cost"
        quantity = typed_outcome == "scoped_quantity"
        cohort = typed_outcome == "cohort_sensitivity"
        metric = typed_outcome == "conditional_metric"
        selection, sources = request.custom_description, []
        expected_id = f"custom-{run_id}"
        if metric and request.recommendation_json and not selection:
            try:
                hypothesis = json.loads(request.recommendation_json)
                selection, sources = hypothesis["description"], hypothesis["source_ids"]
                expected_id = "rec-" + hashlib.sha256(request.portfolio_sha256 + request.recommendation_json).hexdigest()
                if request.scenario_id != expected_id or not isinstance(selection, str) or not isinstance(sources, list):
                    raise ValueError("bad recommendation")
            except (TypeError, ValueError, KeyError):
                context.abort(grpc.StatusCode.INTERNAL, "Scenario Agent returned invalid recommendation evidence")
        # These reports must never carry an Engine spec, market snapshot or module.
        if (not selection or (not metric and request.recommendation_json) or request.end_date or prepared.generated
                or {field.name for field, _ in plan.ListFields()} != {"context"}
                or scope.HasField("issuer_interest") or scope.HasField("tanker_flow")
                or scope.generated_modules or scope.shock_overrides or list(scope.source_ids) != sources
                or scope.selected_recommendation_json != request.recommendation_json or scope.run_id != run_id
                or scope.scenario_id != expected_id
                or scope.portfolio_snapshot_id != request.portfolio_snapshot_id
                or scope.portfolio_sha256 != request.portfolio_sha256
                or scope.selection_reason != selection
                or not scope.title or not scope.source or sum((transfers, gas, sweep, cost, quantity, cohort, metric)) != 1):
            context.abort(grpc.StatusCode.INTERNAL, "Scenario Agent returned an invalid non-portfolio plan")
        if transfers and (inputs.stated_transfers.window_days != 7
                          or not inputs.stated_transfers.HasField("completed_transfers")
                          or inputs.stated_transfers.completed_transfers != 0):
            context.abort(grpc.StatusCode.INTERNAL, "Scenario Agent returned an invalid stated outcome")
        if gas and not self._valid_capacity(inputs.gas_capacity):
            context.abort(grpc.StatusCode.INTERNAL, "Scenario Agent returned invalid capacity evidence")
        if sweep and not self._valid_tanker_sensitivity(inputs.tanker_sensitivity):
            context.abort(grpc.StatusCode.INTERNAL, "Scenario Agent returned an invalid sensitivity grid")
        assembled = report_pb.RunReport(context=scope)
        if prepared.HasField("non_portfolio_plan"):
            assembled.non_portfolio_plan.CopyFrom(prepared.non_portfolio_plan)
        report = assembled.report
        report.scenario_id, report.run_id, report.title = scope.scenario_id, run_id, scope.title
        report.source = scope.source
        report.limitations.extend(scope.assumptions)
        report.coverage.SetInParent()  # No market or portfolio coverage is asserted.
        report.passport.selection_reason = scope.selection_reason
        report.passport.scenario_assumptions.extend(scope.assumptions)
        report.passport.source_ids.extend(scope.source_ids)
        if transfers:
            report.stated_transfers.CopyFrom(inputs.stated_transfers)
        elif sweep:
            spec = inputs.tanker_sensitivity
            report.tanker_sensitivity.CopyFrom(spec)
            for affected in spec.affected_pct:
                for cancelled in spec.cancelled_within_affected_pct:
                    report.tanker_sensitivity.points.add(affected_pct=affected,
                        cancelled_within_affected_pct=cancelled, lost_bps_of_baseline=affected * cancelled)
        elif metric:
            spec = prepared.non_portfolio_plan.conditional_metric
            channel = spec.channel
            labels, axis, calculate = self._conditional_contract(channel)
            result = report.conditional_metric
            result.channel, result.parameter_basis = channel, "agent_illustrative"
            result.input_label, result.output_label = labels
            for bps in axis:
                result.points.add(input_bps=bps, value=calculate(bps))
        elif cohort:
            spec = prepared.non_portfolio_plan.cohort_sensitivity
            result = report.cohort_sensitivity
            result.channel, result.grid_version, result.parameter_basis = spec.channel, spec.grid_version, "agent_illustrative"
            result.denominator, result.first_axis, result.second_axis = spec.denominator, spec.first_axis, spec.second_axis
            for a in spec.cohort_share_pct:
                for b in spec.within_cohort_pct:
                    result.points.add(cohort_share_pct=a, within_cohort_pct=b, effect_bps_of_base=a * b)
        elif quantity:
            spec = prepared.non_portfolio_plan.scoped_quantity
            result = report.scoped_quantity
            result.channel, result.months, result.parameter_basis = spec.channel, spec.months, "agent_illustrative"
            result.relative_end, result.relative_start = spec.relative_end, spec.relative_start
            for restricted in spec.restricted_pct:
                result.points.add(restricted_pct=restricted, not_restricted_by_this_measure_pct=100 - restricted)
        elif cost:
            spec = prepared.non_portfolio_plan.fixed_base_cost
            result = report.fixed_base_cost
            result.channel, result.exposure_units, result.parameter_basis = spec.channel, spec.exposure_units, "agent_illustrative"
            for bps in spec.rate_decrease_bps:
                result.points.add(rate_decrease_bps=bps, savings_units=spec.exposure_units * bps / 10_000)
        else:
            report.gas_capacity.CopyFrom(inputs.gas_capacity)
            report.passport.market_cutoff = inputs.gas_capacity.reference.as_of
            for row in inputs.gas_capacity.reference.editions:
                report.gas_capacity.volume_bcm.append(round(row.bcf_per_year * 0.5 * (6 / 12) * 0.028316846592, 2))
                report.passport.source_ids.append(row.source_url)
        if isinstance(context, run_jobs.JobContext):
            context.executing()
            context.persist(assembled)
        else:
            self.reports.persist(assembled, UUID(run_id), context)
        return report

    @staticmethod
    def _nonportfolio_inputs(prepared):
        scope = prepared.comparison.context
        old = [name for name in ("stated_transfers", "gas_capacity", "tanker_sensitivity") if scope.HasField(name)]
        if not prepared.HasField("non_portfolio_plan"):
            if len(old) != 1:
                raise ValueError("invalid legacy scope")
            return scope
        plan = prepared.non_portfolio_plan
        name = plan.WhichOneof("requested_outcome")
        extra = {"stated_transfers": report_pb.MARKET_REACTION, "gas_capacity": report_pb.ACTUAL_GAS_DELIVERIES,
                 "tanker_sensitivity": report_pb.ABSOLUTE_TANKER_FLOW, "fixed_base_cost": report_pb.EXPORT_VOLUMES,
                 "cohort_sensitivity": report_pb.OTHER_EVENT_CHANNELS,
                 "conditional_metric": report_pb.OTHER_EVENT_CHANNELS}
        quantity_contract = {
            scenario_pb.BOSPORUS_OIL_TANKER_FLOW: (report_pb.ABSOLUTE_TRANSIT_VOLUME, "bosporus_cargo_grid_v1"),
            scenario_pb.PANAMA_CONTRACT_RETURN_ELIGIBILITY: (report_pb.ACTUAL_VOYAGE_RETURNS, "panama_contract_grid_v1"),
            scenario_pb.EU_RUSSIAN_LNG_CONTRACT_ELIGIBILITY: (
                report_pb.ACTUAL_LNG_DELIVERIES, "eu_russian_lng_contract_grid_v1"),
            scenario_pb.OPEC_PLUS_QUOTA_REDUCTION: (report_pb.ACTUAL_CRUDE_OUTPUT, "opec_plus_quota_grid_v1"),
        }.get(plan.scoped_quantity.channel) if name == "scoped_quantity" else None
        if quantity_contract:
            extra["scoped_quantity"] = quantity_contract[0]
        if (old or name not in extra or not plan.no_module or len(plan.uncovered_effects) != 2
                or set(plan.uncovered_effects) != {report_pb.PORTFOLIO_VALUATION, extra[name]}):
            raise ValueError("invalid typed scope")
        inputs = report_pb.ReportContext()
        if name == "stated_transfers":
            spec = plan.stated_transfers
            if spec.basis != report_pb.SUPPLIED_IN_TEXT or not spec.HasField("completed_transfers"):
                raise ValueError("invalid transfer basis")
            inputs.stated_transfers.window_days = spec.days_before_suspension
            inputs.stated_transfers.completed_transfers = spec.completed_transfers
        elif name == "gas_capacity":
            spec = plan.gas_capacity
            if (spec.operating_condition_basis != report_pb.SUPPLIED_IN_TEXT
                    or spec.rating_basis != report_pb.VERIFIED_REFERENCE):
                raise ValueError("invalid capacity basis")
            inputs.gas_capacity.reference.CopyFrom(spec.rated_capacity_bcf_per_year)
            inputs.gas_capacity.months, inputs.gas_capacity.utilization = spec.months, spec.utilization_pct / 100
        elif name == "conditional_metric":
            spec = plan.conditional_metric
            if (spec.basis != report_pb.AGENT_ILLUSTRATIVE or not spec.evidence
                    or spec.evidence != scope.selection_reason):
                raise ValueError("conditional metric evidence mismatch")
            SimulationService._conditional_contract(spec.channel)
        elif name == "cohort_sensitivity":
            spec = plan.cohort_sensitivity
            second_axis = [1, 3, 5] if spec.channel == scenario_pb.ELECTRONICS_TARIFF_SAVINGS else [20, 50, 80]
            if (spec.channel not in scenario_pb.CohortChannel.values() or spec.channel == 0
                    or spec.grid_basis != report_pb.AGENT_ILLUSTRATIVE or spec.grid_version != "trade_cohort_v1"
                    or list(spec.cohort_share_pct) != [25, 50, 75] or list(spec.within_cohort_pct) != second_axis
                    or not all(0 < len(s) <= 300 and s.isprintable()
                               for s in (spec.denominator, spec.first_axis, spec.second_axis))):
                raise ValueError("invalid cohort sensitivity inputs")
        elif name == "scoped_quantity":
            spec = plan.scoped_quantity
            axis = list(spec.restricted_pct)
            horizon = {
                scenario_pb.EU_RUSSIAN_LNG_CONTRACT_ELIGIBILITY: (0, "end_of_next_winter", ""),
                scenario_pb.OPEC_PLUS_QUOTA_REDUCTION: (0, "", "one_month_after_relief"),
            }.get(spec.channel, (3, "", ""))
            if (not quantity_contract or spec.grid_version != quantity_contract[1]
                    or (spec.months, spec.relative_end, spec.relative_start) != horizon
                    or spec.period_basis != report_pb.SUPPLIED_IN_TEXT or spec.share_basis != report_pb.AGENT_ILLUSTRATIVE
                    or not 2 <= len(axis) <= 5 or axis != sorted(set(axis)) or not 0 < axis[0] <= axis[-1] < 100):
                raise ValueError("invalid scoped quantity inputs")
        elif name == "fixed_base_cost":
            spec = plan.fixed_base_cost
            axis = list(spec.rate_decrease_bps)
            if (spec.channel != "gulf_marine_insurance" or spec.grid_version != "gulf_premium_grid_v1"
                    or spec.exposure_basis != report_pb.AGENT_ILLUSTRATIVE or spec.rate_basis != report_pb.AGENT_ILLUSTRATIVE
                    or not 0 < spec.exposure_units <= 1_000_000_000 or not 2 <= len(axis) <= 5
                    or axis != sorted(set(axis)) or not 0 < axis[0] <= axis[-1] <= 10_000):
                raise ValueError("invalid fixed-base cost inputs")
        else:
            spec = plan.tanker_sensitivity
            if (spec.horizon_basis != report_pb.SUPPLIED_IN_TEXT or spec.grid_basis != report_pb.AGENT_ILLUSTRATIVE
                    or spec.grid_version != "hormuz_insurance_grid_v1"):
                raise ValueError("invalid sensitivity basis")
            inputs.tanker_sensitivity.parameter_basis = "agent_illustrative"
            inputs.tanker_sensitivity.months = spec.months
            inputs.tanker_sensitivity.affected_pct.extend(spec.affected_pct_of_baseline)
            inputs.tanker_sensitivity.cancelled_within_affected_pct.extend(spec.cancelled_pct_of_affected_after_replacement)
        return inputs

    @staticmethod
    def _conditional_contract(channel):
        contracts = {
            scenario_pb.BANK_CAPITAL_BUFFER: (("Повышение надбавки, п. п.", "Изменение запаса на 100 ₽ взвешенных по риску активов, ₽"),
                (25, 50, 100), lambda bps: -bps / 100),
            scenario_pb.LNG_REPLACEMENT_MARGIN: (("Замещение затронутого объёма, %", "Маржа после доставки на 100 единиц базовой маржи"),
                (2500, 5000, 7500, 10_000), lambda bps: bps / 100),
            scenario_pb.BRENT_PRICE_INDEX: (("Заданный шок Brent, %", "Условный индекс Brent, база = 100"),
                (-1000, -500, 500, 1000), lambda bps: 100 + bps / 100),
            scenario_pb.CONTRACT_PAYMENT: (("Оплаченная доля, %", "Поступило на 100 единиц стоимости контракта"),
                (5000, 7500, 10_000), lambda bps: bps / 100),
        }
        if channel not in contracts:
            raise ValueError("unknown conditional metric")
        return contracts[channel]

    @staticmethod
    def _valid_tanker_sensitivity(spec):
        return (spec.parameter_basis == "agent_illustrative" and spec.months == 1 and not spec.points
                and all(2 <= len(axis) <= 5 and list(axis) == sorted(set(axis)) and axis[-1] <= 100
                        for axis in (spec.affected_pct, spec.cancelled_within_affected_pct)))

    @staticmethod
    def _valid_capacity(outcome):
        reference = outcome.reference
        if (reference.dataset != "eia.maghreb_europe.reference_capacity" or len(reference.editions) != 2
                or outcome.months != 6 or outcome.utilization != 0.5 or outcome.volume_bcm):
            return False
        try:
            cutoff = date.fromisoformat(reference.as_of)
            return (len({row.edition_date for row in reference.editions}) == 2
                    and len({row.sha256 for row in reference.editions}) == 2
                    and all(date.fromisoformat(row.edition_date) < date.fromisoformat(row.available_from) <= cutoff
                            and row.source_url.startswith("https://www.eia.gov/international/")
                            and re.fullmatch(r"[0-9a-f]{64}", row.sha256)
                            and row.source_table > 0 and 0 < row.bcf_per_year < 10_000
                            for row in reference.editions))
        except ValueError:
            return False

    def GetSavedReport(self, request, context):
        self._authorize(context, self.gateway_auth)
        if len(request.portfolio_sha256) != 32:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "portfolio SHA-256 required")
        if self.reports is None:
            context.abort(grpc.StatusCode.UNAVAILABLE, "run results database unavailable")
        saved = self.reports.read(request.run_id, context)
        if (not hmac.compare_digest(saved.context.portfolio_sha256, request.portfolio_sha256)
                or not saved.report.HasField("passport")):
            context.abort(grpc.StatusCode.NOT_FOUND, "run report not found")
        return saved.report

    def RunComparison(self, request, context):
        self.authorize(context)
        if (request.context.generated_modules or request.context.HasField("issuer_interest")
                or request.context.HasField("tanker_flow") or request.context.HasField("stated_transfers")
                or request.context.HasField("gas_capacity") or request.context.HasField("tanker_sensitivity")):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "this comparison requires the scenario planner")
        return self._compare(request, context)

    def _compare(self, request, context, *, generated=frozenset(), use_target_profile=False):
        if self.reports is None:
            context.abort(grpc.StatusCode.UNAVAILABLE, "run results database unavailable")
        try:
            run_id = UUID(request.context.run_id)
            if run_id != UUID(request.base.run_id):
                raise ValueError("comparison run id must match branch request")
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, f"invalid comparison: {exc}")
        if request.ByteSize() > MAX_REQUEST:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "comparison request exceeds RPC limit")
        if request.unmodeled_positions and (request.HasField("rebalance")
                or len(request.tickers) + request.unmodeled_positions > 128):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid partial portfolio coverage")
        snapshot = request.base.snapshot_json
        use_market = request.HasField("market_inputs")
        if bool(snapshot) == use_market:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "provide either a prepared snapshot or Market Data inputs")
        issuer = request.context.HasField("issuer_interest")
        tanker = request.context.HasField("tanker_flow")
        if tanker and (issuer or generated or request.tickers or request.HasField("rebalance") or use_market
                       or len(request.context.portfolio_sha256) != 32):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "tanker flow is not a portfolio valuation")
        if issuer and (request.tickers or request.HasField("rebalance") or not use_market
                       or not request.market_inputs.expected_snapshot_sha256
                       or request.market_inputs.baselines or request.market_inputs.bindings):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "issuer sensitivity is not a portfolio valuation")
        # Only the trusted planner can mark refs generated; Registry still enforces the origin UUID.
        base_doc, branch_id = self._assemble(request.base, context, approved_only=True, generated=generated)
        stress_request = pb.RunRequest(run_id=branch_id, modules=request.base.modules,
                                       scenario_yaml=request.stress_scenario_yaml)
        stress_doc, _ = self._assemble(stress_request, context, definitions=base_doc["modules"])
        scenarios = (base_doc, stress_doc)
        if issuer:
            try:
                validate_issuer_drivers(request.context.issuer_interest, *scenarios)
            except ValueError:
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "issuer sensitivity inputs do not match report scope")
        if tanker:
            try:
                validate_tanker_inputs(request.context.tanker_flow, request.base.modules, snapshot, *scenarios)
            except (ValueError, TypeError, ArithmeticError, RecursionError):
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid tanker flow assumptions")
        plans = tuple(self._compile(doc, context) for doc in scenarios)
        decision_marks, market_observations = {}, []
        scenario_assumptions = list(request.context.assumptions)
        if use_market:
            snapshot, assumptions, decision_marks = self._market_inputs(request.market_inputs, scenarios, plans, context)
            if request.market_inputs.baselines:
                updated = tuple(self._compile(doc, context) for doc in scenarios)
                if any(old.requirements != new.requirements for old, new in zip(plans, updated)):
                    context.abort(grpc.StatusCode.INTERNAL, "baseline values changed market requirements")
                plans = updated
            market_observations = assumptions
            request.context.assumptions.extend(assumptions)
        base, stress = (self._execute(doc, branch_id, plan, snapshot, context)
                        for doc, plan in zip(scenarios, plans))
        try:
            modules = request.base.modules
            left, right = (report_pb.Branch(result=result, modules=modules) for result in (base, stress))
            if tanker:
                report = compare_tanker_flow(request.context, left, right, request.unmodeled_positions)
            elif issuer:
                report = compare_issuer_interest(request.context, left, right, request.unmodeled_positions)
            else:
                report = compare_branches(request.context, left, right, tuple(request.tickers),
                                          unmodeled_positions=request.unmodeled_positions)
            profile = self.target_profile if use_target_profile and not issuer and not tanker and use_market else None
            if profile and (profile.portfolio_sha256 != request.context.portfolio_sha256
                            or profile.portfolio_id != request.context.portfolio_snapshot_id):
                profile = None
            if request.HasField("rebalance"):
                report.report.decision.CopyFrom(compare_decisions(request.rebalance, scenarios, (base, stress),
                                                                   decision_marks, request.tickers))
            elif profile:
                if (set(request.tickers) == {row.ticker for row in profile.weights}
                        and request.unmodeled_positions == profile.excluded_count
                        and all(decision_marks.get(f"asset_price_{row.ticker}") == profile.mark_date for row in profile.weights)):
                    report.report.decision.CopyFrom(compare_decisions(request.rebalance, scenarios, (base, stress),
                        decision_marks, request.tickers, profile=profile))
                    if len(report.report.decision.base.series) == 5:
                        self._decision_var(report.report.decision, report.report, context)
                else:
                    report.report.limitations.append("Профиль целевых весов не исполнен: неполный набор покрытых бумаг "
                                                     "или нет общей предусмотренной профилем отметки цен.")
            if (use_market or tanker) and len(request.context.portfolio_sha256) == 32:
                passport = report.report.passport
                passport.selection_reason = request.context.selection_reason
                passport.source_ids.extend(request.context.source_ids)
                passport.scenario_assumptions.extend(scenario_assumptions)
                if use_market:
                    passport.market_cutoff = request.market_inputs.observation_as_of or date.fromordinal(
                        date.fromisoformat(base_doc["timeline"]["start"]).toordinal() - 1).isoformat()
                passport.market_observations.extend(market_observations)
                passport.snapshot_sha256 = base.snapshot_sha256
                passport.stress_sha256 = stress.specification_sha256
                passport.shock_overrides.extend(request.context.shock_overrides)
                for ref in sorted(modules, key=_ref_key):
                    passport.modules.add(id=ref.id, version=ref.version, sha256=ref.sha256.hex())
                if report.report.HasField("decision") and not generated and passport.shock_overrides:
                    comparable = [request.context.portfolio_sha256.hex(), base.snapshot_sha256,
                                  base.specification_sha256, hashlib.sha256(request.base.scenario_yaml).hexdigest(),
                                  sorted((ref.id, ref.version, ref.sha256.hex()) for ref in modules),
                                  request.rebalance.SerializeToString(deterministic=True).hex()
                                  if request.HasField("rebalance") else report.report.decision.target_allocation.execution_sha256]
                    passport.comparison_key = hashlib.sha256(json.dumps(comparable).encode()).hexdigest()
        except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, f"invalid comparison: {exc}")
        if report.ByteSize() > MAX_REPORT_BYTES:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "comparison report exceeds RPC limit")
        if isinstance(context, run_jobs.JobContext):
            context.persist(report)
        else:
            self.reports.persist(report, run_id, context)
        return report.report


def create_server(registry, engine, agent_token, coordinator_token, engine_token, store=None, *,
                  market=None, market_token=None, planner=None, plan_token=None, gateway_token=None,
                  workers=None):
    service = SimulationService(registry, engine, agent_token, coordinator_token, engine_token, store=store,
                                market=market, market_token=market_token, planner=planner,
                                plan_token=plan_token, gateway_token=gateway_token)
    server = grpc.server(
        ThreadPoolExecutor(max_workers=8),
        maximum_concurrent_rpcs=8,
        options=(("grpc.max_receive_message_length", MAX_REPORT_BYTES),
                 ("grpc.max_send_message_length", MAX_REPORT_BYTES)),
    )
    rpc.add_SimulationServiceServicer_to_server(service, server)
    report_rpc.add_ComparisonServiceServicer_to_server(service, server)
    if planner is not None:
        scenario_rpc.add_ScenarioRunnerServicer_to_server(service, server)
        if service.jobs is not None and workers is not None:
            service.jobs.initialize()
            workers.append(run_jobs.Workers(service.jobs, service._run_scenario, scenario_pb.RunScenarioRequest))
    if service.reports is not None:
        report_store.rpc.add_ReportStoreServicer_to_server(service.reports, server)
    return server


def main():
    store = report_store.ReportStore(os.environ["POSTGRES_PASSWORD"])
    store.initialize()
    with (grpc.insecure_channel(os.environ.get("REGISTRY_TARGET", "module-registry:50051")) as registry_channel,
          grpc.insecure_channel(os.environ.get("ENGINE_TARGET", "simulation-engine:50054")) as engine_channel,
          grpc.insecure_channel(os.environ.get("MARKET_DATA_TARGET", "market-data-rpc:50057"),
              options=(("grpc.max_receive_message_length", MARKET_LIMIT),)) as market_channel,
          grpc.insecure_channel(os.environ.get("SCENARIO_AGENT_TARGET", "scenario-agent:50053")) as planner_channel):
        plan_token = os.getenv("SCENARIO_PLAN_TOKEN") or None
        workers = []
        server = create_server(
            registry_rpc.ModuleRegistryStub(registry_channel),
            engine_rpc.SimulationEngineStub(engine_channel),
            os.environ["SIMULATION_AGENT_TOKEN"],
            os.environ["REGISTRY_COORDINATOR_TOKEN"],
            os.environ["ENGINE_SERVICE_TOKEN"],
            store=store,
            market=market_rpc.MarketDataStub(market_channel),
            market_token=os.environ["MARKET_DATA_SNAPSHOT_TOKEN"],
            planner=report_rpc.ScenarioPlannerStub(planner_channel) if plan_token else None,
            plan_token=plan_token, gateway_token=os.getenv("SIMULATION_GATEWAY_TOKEN") or None,
            workers=workers,
        )
        server.add_insecure_port(os.environ.get("SIMULATION_LISTEN", "0.0.0.0:50052"))
        server.start()
        LOG.info("Simulation Service is listening for internal Run calls")
        try:
            server.wait_for_termination()
        except KeyboardInterrupt:
            server.stop(grace=5).wait()
        finally:
            for worker in workers:
                worker.stop.set()


if __name__ == "__main__":
    main()
