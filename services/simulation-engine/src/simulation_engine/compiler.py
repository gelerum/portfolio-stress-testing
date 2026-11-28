"""Validate all producers and derive the stable current-day dependency graph."""

from dataclasses import dataclass, field
from datetime import date
from graphlib import CycleError, TopologicalSorter

from .contracts import Contribution, Driver, Regression, SimulationError, Specification, TrainingSeries, day
from .expressions import ExpressionCompiler, Kind, Program, Value, check_value, field_kind

MAX_DAYS = 3660
MAX_EVALUATION_NODES = 2_000_000


@dataclass(slots=True)
class Effect:
    module: str
    spec: Contribution
    program: Program


@dataclass(slots=True)
class RegressionProgram:
    spec: Regression
    predict: tuple[Program, ...]


@dataclass(slots=True)
class Node:
    location: str
    program: Program | None = None
    driver: Driver | None = None
    effects: list[Effect] = field(default_factory=list)
    regression: RegressionProgram | None = None

    @property
    def dependencies(self) -> list[str]:
        programs = [effect.program for effect in self.effects]
        if self.program is not None:
            programs.append(self.program)
        if self.regression is not None:
            programs.extend(self.regression.predict)
        return sorted(frozenset().union(*(program.current for program in programs)))


@dataclass(slots=True)
class Model:
    spec: Specification
    start: date
    days: int
    sessions: frozenset[date]
    nodes: dict[str, Node]  # topological order
    driver_values: dict[str, dict[date, Value]]
    observed_reads: set[tuple[str, int]]
    datasets: dict[str, str]


def _match(actual: Kind, expected: Kind, location: str):
    if actual != expected:
        raise SimulationError("type_mismatch", location, "expression and destination differ in kind or unit")


def _training_kind(expr: ExpressionCompiler, source: TrainingSeries, location: str) -> Kind:
    types = []
    for key, registry in ((source.observed, expr.observed), (source.simulated, expr.fields)):
        if key is not None:
            if key not in registry:
                raise SimulationError("unknown_reference", location, f"undeclared training series {key}")
            types.append(registry[key])
    if types[0] is None or any(item != types[0] for item in types):
        raise SimulationError(
            "type_mismatch", location, "training series must be numeric and unit-compatible"
        )
    return types[0]


def _regression(expr, regression, start, location, params, kind):
    if len(regression.features) != len(regression.predict):
        raise SimulationError(
            "invalid_regression", location, "features and predict must have the same length"
        )
    if day(regression.fit.start) > start or regression.fit.min_samples <= len(regression.features):
        raise SimulationError(
            "invalid_regression",
            location,
            "fit.start must be <= simulation start; sample count must cover the intercept and all features",
        )
    fit = regression.fit
    if fit.end is not None and (fit.window_days is not None or not day(fit.start) <= day(fit.end) < start):
        raise SimulationError(
            "invalid_regression",
            location,
            "fixed training dates must precede the run and exclude window_days",
        )
    _match(_training_kind(expr, regression.target, location), kind, location)
    programs = []
    for feature, predicted in zip(regression.features, regression.predict, strict=True):
        program = expr.compile(predicted, location, params)
        _match(_training_kind(expr, feature, location), program.kind, location)
        programs.append(program)
    return RegressionProgram(regression, tuple(programs))


def _prepare_drivers(spec, start, end):
    values = {}
    for name, driver in spec.drivers.items():
        loc = f"drivers.{name}"
        if name not in spec.fields or spec.fields[name].session_only:
            raise SimulationError(
                "invalid_driver", loc, "driver requires a declared field not limited to sessions"
            )
        check_value(driver.default, spec.fields[name], loc)
        by_date = {}
        for period in driver.periods:
            first, last = day(period.start), day(period.end)
            if not start <= first <= last <= end:
                raise SimulationError("invalid_driver", loc, "period must be inside the timeline")
            check_value(period.value, spec.fields[name], loc)
            for ordinal in range(first.toordinal(), last.toordinal() + 1):
                when = date.fromordinal(ordinal)
                if when in by_date:
                    raise SimulationError("invalid_driver", loc, "driver periods overlap")
                by_date[when] = period.value
        values[name] = by_date
    return values


def compile_model(spec: Specification) -> Model:
    start, end = day(spec.timeline.start), day(spec.timeline.end)
    days = (end - start).days + 1
    if not 1 <= days <= MAX_DAYS:
        raise SimulationError(
            "invalid_timeline", "timeline", f"expected a horizon of 1..{MAX_DAYS} calendar days"
        )
    sessions = frozenset(day(d) for d in (spec.timeline.sessions or []))
    if len(sessions) != len(spec.timeline.sessions or []) or any(not start <= d <= end for d in sessions):
        raise SimulationError(
            "invalid_calendar", "timeline.sessions", "sessions must be unique days inside the timeline"
        )
    if any(f.session_only for f in spec.fields.values()) and spec.timeline.sessions is None:
        raise SimulationError(
            "invalid_calendar", "timeline.sessions", "session-only fields require an explicit calendar"
        )
    if any(f.session_only for f in spec.observed.values()):
        raise SimulationError("invalid_calendar", "observed", "session_only applies only to simulated fields")

    fields = {name: field_kind(value, f"fields.{name}") for name, value in spec.fields.items()}
    observed = {name: field_kind(value, f"observed.{name}") for name, value in spec.observed.items()}
    expr = ExpressionCompiler(fields, observed)
    driver_values = _prepare_drivers(spec, start, end)
    nodes = {}
    datasets: dict[str, str] = {}

    def register(name, node):
        if name not in fields:
            raise SimulationError("unknown_reference", node.location, f"undeclared field {name}")
        if name in nodes:
            raise SimulationError(
                "duplicate_producer", node.location, f"{name} already produced by {nodes[name].location}"
            )
        nodes[name] = node

    for name, driver in spec.drivers.items():
        register(name, Node(f"drivers.{name}", driver=driver))
    for name, reducer in spec.reducers.items():
        loc = f"reducers.{name}"
        if name not in fields or fields[name] is None:
            raise SimulationError("invalid_reducer", loc, "contributions require a declared numeric field")
        base = expr.compile(reducer.base, loc, {}) if reducer.base is not None else None
        if base is not None:
            _match(base.kind, fields[name], loc)
        else:
            expr.lags[name] = max(1, expr.lags.get(name, 0))
        register(name, Node(loc, program=base))

    for module_id, module in sorted(spec.modules.items()):
        loc = f"modules.{module_id}"
        if not module.outputs and not module.contributions:
            raise SimulationError("empty_module", loc, "module produces nothing")
        for alias, requirement in sorted((module.inputs or {}).items()):
            here = f"{loc}.inputs.{alias}"
            if alias not in observed:
                raise SimulationError(
                    "unknown_reference", here, "input is absent from the scenario's observed fields"
                )
            _match(field_kind(requirement, here), observed[alias], here)
            if datasets.setdefault(alias, requirement.dataset) != requirement.dataset:
                raise SimulationError(
                    "dataset_conflict", here, "modules sharing this alias require different datasets"
                )
        for key, const in module.parameters.items():
            expr.compile(const, f"{loc}.parameters.{key}", {})
        for key, output in sorted(module.outputs.items()):
            where = f"{loc}.outputs.{key}"
            if key not in fields:
                raise SimulationError("unknown_reference", where, "undeclared output field")
            if isinstance(output, Regression):
                program = _regression(expr, output, start, where, module.parameters, fields[key])
                register(key, Node(where, regression=program))
            else:
                program = expr.compile(output, where, module.parameters)
                _match(program.kind, fields[key], where)
                register(key, Node(where, program=program))
        for target, effect in sorted(module.contributions.items()):
            where = f"{loc}.contributions.{target}"
            if target not in spec.reducers:
                raise SimulationError("unknown_reducer", where, "target has no reducer")
            program = expr.compile(effect.value, where, module.parameters)
            _match(program.kind, fields[target] if effect.kind == "absolute" else (), where)
            nodes[target].effects.append(Effect(module_id, effect, program))

    for name in sorted(fields):
        if name not in nodes:
            raise SimulationError("missing_producer", f"fields.{name}", "field has no producer")
        if spec.fields[name].session_only:
            expr.lags[name] = max(1, expr.lags.get(name, 0))
        if name in spec.reducers and not nodes[name].effects:
            raise SimulationError("missing_contribution", f"reducers.{name}", "reducer has no contributors")
    for name in sorted(set(spec.initial) | set(expr.lags)):
        loc = f"initial.{name}"
        expected = expr.lags.get(name, 0)
        values = spec.initial.get(name, [])
        if expected == 0 or len(values) != expected or start.toordinal() <= expected:
            raise SimulationError(
                "invalid_initial", loc, f"need exactly {expected} preceding values for a used lag"
            )
        for index, value in enumerate(values):
            check_value(value, spec.fields[name], f"{loc}.{index}")

    graph = TopologicalSorter({name: nodes[name].dependencies for name in sorted(nodes)})
    try:
        order = tuple(graph.static_order())
    except CycleError as exc:
        raise SimulationError("same_day_cycle", "modules", " → ".join(exc.args[1])) from None
    if days * (expr.nodes + len(nodes)) > MAX_EVALUATION_NODES:
        raise SimulationError("work_limit", "spec", "horizon × expression size exceeds evaluation budget")
    return Model(
        spec,
        start,
        days,
        sessions,
        {name: nodes[name] for name in order},
        driver_values,
        expr.observations,
        datasets,
    )
