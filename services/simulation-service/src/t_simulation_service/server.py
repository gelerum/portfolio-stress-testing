"""Internal Scenario Agent endpoint. The Engine itself receives only bytes."""

import hashlib
import hmac
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from uuid import UUID, uuid4

import grpc
from calculate_risk import calculate_risk
from simulation_engine import SimulationError
from simulation_engine.documents import MAX_SNAPSHOT_BYTES, MAX_YAML_BYTES, _read_yaml, read_module

from . import report_store
from .decision import compare_decisions
from .result_delivery import MAX_REPORT_BYTES, compare_branches

LOG = logging.getLogger(__name__)

registry_pb, registry_rpc = grpc.protos_and_services("module_registry/v1/registry.proto")
engine_pb, engine_rpc = grpc.protos_and_services("engine_rpc/v1/engine.proto")
pb, rpc = grpc.protos_and_services("simulation_service/v1/simulation.proto")
report_pb, report_rpc = grpc.protos_and_services("result_delivery/v1/report.proto")
market_pb, market_rpc = grpc.protos_and_services("market_data/v1/market.proto")
_, scenario_rpc = grpc.protos_and_services("scenario_agent/v1/scenario.proto")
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

    def RunScenario(self, request, context):
        self._authorize(context, self.gateway_auth)
        if (len(request.portfolio_sha256) != 32 or not request.portfolio_snapshot_id
                or bool(request.scenario_id) == bool(request.custom_description)):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected one scenario input, portfolio and digest")
        if self.reports is None:
            context.abort(grpc.StatusCode.UNAVAILABLE, "run results database unavailable")
        remaining = context.time_remaining()
        if not context.is_active() or (remaining is not None and remaining <= 0):
            context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "run ended before planning")
        run_id = str(uuid4())
        try:
            prepared = self.planner.BuildScenario(report_pb.BuildScenarioRequest(selection=request, run_id=run_id),
                metadata=self.plan_metadata, timeout=min(535, remaining) if remaining is not None else 535)
        except grpc.RpcError as exc:
            code = exc.code()
            if code not in (grpc.StatusCode.NOT_FOUND, grpc.StatusCode.FAILED_PRECONDITION,
                            grpc.StatusCode.INVALID_ARGUMENT, grpc.StatusCode.DEADLINE_EXCEEDED):
                code = grpc.StatusCode.UNAVAILABLE
            detail = exc.details()
            public_codes = {grpc.StatusCode.FAILED_PRECONDITION: {
                "module_review_failed", "recommendation_plan_unavailable",
            }}
            if request.custom_description:
                public_codes.update({grpc.StatusCode.INVALID_ARGUMENT: {
                    "custom_needs_parameters", "custom_shock_out_of_range", "custom_model_unavailable",
                }, grpc.StatusCode.NOT_FOUND: {"custom_template_unavailable"}})
            public_gap = (code == grpc.StatusCode.FAILED_PRECONDITION and detail.startswith("planning_gap:")
                          and 0 < len(detail.removeprefix("planning_gap:")) <= 1500)
            context.abort(code, detail if public_gap or detail in public_codes.get(code, ()) else "scenario planning failed")
        expected_id = f"custom-{run_id}" if request.custom_description else request.scenario_id
        plan = prepared.comparison
        generated = frozenset(_ref_key(item.ref) for item in prepared.generated)
        if (len(generated) != len(prepared.generated) or not generated <= {_ref_key(ref) for ref in plan.base.modules}
                or any(not item.review_id for item in prepared.generated)
                or plan.context.generated_modules
                or plan.context.run_id != run_id or plan.base.run_id != run_id or not plan.HasField("market_inputs")
                or plan.context.scenario_id != expected_id
                or plan.context.selected_recommendation_json != request.recommendation_json
                or plan.context.portfolio_snapshot_id != request.portfolio_snapshot_id):
            context.abort(grpc.StatusCode.INTERNAL, "Scenario Agent returned a different plan")
        plan.context.generated_modules.extend(prepared.generated)
        plan.context.portfolio_sha256 = request.portfolio_sha256
        return self._compare(plan, context, generated=generated)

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
        if request.context.generated_modules:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "only the scenario planner can attest generated modules")
        return self._compare(request, context)

    def _compare(self, request, context, *, generated=frozenset()):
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
        # Only the trusted planner can mark refs generated; Registry still enforces the origin UUID.
        base_doc, branch_id = self._assemble(request.base, context, approved_only=True, generated=generated)
        stress_request = pb.RunRequest(run_id=branch_id, modules=request.base.modules,
                                       scenario_yaml=request.stress_scenario_yaml)
        stress_doc, _ = self._assemble(stress_request, context, definitions=base_doc["modules"])
        scenarios = (base_doc, stress_doc)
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
            report = compare_branches(request.context, report_pb.Branch(result=base, modules=modules),
                                      report_pb.Branch(result=stress, modules=modules), tuple(request.tickers),
                                      unmodeled_positions=request.unmodeled_positions)
            if request.HasField("rebalance"):
                report.report.decision.CopyFrom(compare_decisions(request.rebalance, scenarios, (base, stress),
                                                                   decision_marks, request.tickers))
            if use_market and len(request.context.portfolio_sha256) == 32:
                passport = report.report.passport
                passport.selection_reason = request.context.selection_reason
                passport.source_ids.extend(request.context.source_ids)
                passport.scenario_assumptions.extend(scenario_assumptions)
                passport.market_cutoff = date.fromordinal(
                    date.fromisoformat(base_doc["timeline"]["start"]).toordinal() - 1).isoformat()
                passport.market_observations.extend(market_observations)
                passport.snapshot_sha256 = base.snapshot_sha256
                passport.stress_sha256 = stress.specification_sha256
                passport.shock_overrides.extend(request.context.shock_overrides)
                for ref in sorted(modules, key=_ref_key):
                    passport.modules.add(id=ref.id, version=ref.version, sha256=ref.sha256.hex())
                if request.HasField("rebalance") and not generated and passport.shock_overrides:
                    comparable = [request.context.portfolio_sha256.hex(), base.snapshot_sha256,
                                  base.specification_sha256, hashlib.sha256(request.base.scenario_yaml).hexdigest(),
                                  sorted((ref.id, ref.version, ref.sha256.hex()) for ref in modules),
                                  request.rebalance.SerializeToString(deterministic=True).hex()]
                    passport.comparison_key = hashlib.sha256(json.dumps(comparable).encode()).hexdigest()
        except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, f"invalid comparison: {exc}")
        if report.ByteSize() > MAX_REPORT_BYTES:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "comparison report exceeds RPC limit")
        self.reports.persist(report, run_id, context)
        return report.report


def create_server(registry, engine, agent_token, coordinator_token, engine_token, store=None, *,
                  market=None, market_token=None, planner=None, plan_token=None, gateway_token=None):
    service = SimulationService(registry, engine, agent_token, coordinator_token, engine_token, store=store,
                                market=market, market_token=market_token, planner=planner,
                                plan_token=plan_token, gateway_token=gateway_token)
    server = grpc.server(
        ThreadPoolExecutor(max_workers=2),
        maximum_concurrent_rpcs=2,
        options=(("grpc.max_receive_message_length", MAX_REPORT_BYTES),
                 ("grpc.max_send_message_length", MAX_REPORT_BYTES)),
    )
    rpc.add_SimulationServiceServicer_to_server(service, server)
    report_rpc.add_ComparisonServiceServicer_to_server(service, server)
    if planner is not None:
        scenario_rpc.add_ScenarioRunnerServicer_to_server(service, server)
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
        )
        server.add_insecure_port(os.environ.get("SIMULATION_LISTEN", "0.0.0.0:50052"))
        server.start()
        LOG.info("Simulation Service is listening for internal Run calls")
        try:
            server.wait_for_termination()
        except KeyboardInterrupt:
            server.stop(grace=5).wait()


if __name__ == "__main__":
    main()
