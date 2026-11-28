"""Bind a frozen point-in-time snapshot, then execute a single daily trajectory."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import date, datetime, time
from types import MappingProxyType

import numpy as np

from .compiler import Model, Node, RegressionProgram, compile_model
from .contracts import SimulationError, Snapshot, TrainingSeries, day, instant
from .documents import read_snapshot, read_spec
from .expressions import Context, Value, check_value, parse_unit

MAX_FIT_WORK = 5_000_000
MAX_TRACE_VALUES = 1_000_000


@dataclass(frozen=True, slots=True)
class FitResult:
    day: str
    samples: int
    observed_samples: int
    simulated_samples: int
    intercept: float
    coefficients: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class ContributionRecord:
    module: str
    target: str
    kind: str
    value: float
    direction: str | None
    absolute: float


@dataclass(frozen=True, slots=True)
class DailyResult:
    day: str
    values: Mapping[str, Value]
    carried_fields: tuple[str, ...]
    reducer_bases: Mapping[str, float]
    contributions: tuple[ContributionRecord, ...]
    fits: Mapping[str, FitResult]


@dataclass(frozen=True, slots=True)
class SimulationResult:
    snapshot_version: str
    cutoff: str
    snapshot_sha256: str
    specification_sha256: str
    days: tuple[DailyResult, ...]
    specification_yaml: bytes = dataclass_field(repr=False)
    snapshot_json: bytes = dataclass_field(repr=False)


def _bind(model: Model, snapshot: Snapshot):
    cutoff = instant(snapshot.cutoff)
    if cutoff > datetime.combine(model.start, time.min, cutoff.tzinfo):
        raise SimulationError(
            "invalid_cutoff",
            "snapshot.cutoff",
            "cutoff must be at or before start-day midnight in its declared offset",
        )
    missing = model.spec.observed.keys() - snapshot.series.keys()
    extra = snapshot.series.keys() - model.spec.observed.keys()
    if missing or extra:
        raise SimulationError(
            "snapshot_fields", "snapshot.series", f"missing={sorted(missing)} extra={sorted(extra)}"
        )
    series_data = {}
    for name, series in snapshot.series.items():
        here = f"snapshot.series.{name}"
        spec = model.spec.observed[name]
        if name in model.datasets and series.dataset != model.datasets[name]:
            raise SimulationError("dataset_mismatch", here, f"expected dataset {model.datasets[name]}")
        if parse_unit(series.unit, here) != parse_unit(spec.unit, here):
            raise SimulationError("type_mismatch", here, "snapshot unit differs from declared unit")
        rows = {}
        for row in series.rows:
            when = day(row.day)
            loc = f"{here}.{row.day}"
            if when >= model.start or instant(row.available_at) > cutoff:
                raise SimulationError(
                    "look_ahead", loc, "observation or revision is beyond the fixed information boundary"
                )
            if when.toordinal() in rows:
                raise SimulationError("duplicate_observation", loc, "snapshot must pin one revision per day")
            rows[when.toordinal()] = check_value(row.value, spec, loc)
        series_data[name] = MappingProxyType(rows)

    fixed = {}
    for name, days in sorted(model.observed_reads):
        key = model.start.toordinal() - days
        if key not in series_data[name]:
            raise SimulationError(
                "missing_observation", f"observed.{name}", f"no observation {days} days before start"
            )
        fixed[name, days] = series_data[name][key]
    return MappingProxyType(series_data), MappingProxyType(fixed)


def _check_work(model: Model):
    fit_work = 0
    traces = model.days * (
        len(model.nodes)
        + sum(
            len(node.effects)
            + bool(node.effects)
            + (len(node.regression.predict) + 5 if node.regression else 0)
            for node in model.nodes.values()
        )
    )
    if traces > MAX_TRACE_VALUES:
        raise SimulationError("work_limit", "timeline", "daily output exceeds trace budget")
    for name, node in model.nodes.items():
        if node.regression is None:
            continue
        fit = node.regression.spec.fit
        width = 1 + len(node.regression.spec.features)
        start = day(fit.start).toordinal()
        last_fit = None
        for index in range(model.days):
            ordinal = model.start.toordinal() + index
            if model.spec.fields[name].session_only and date.fromordinal(ordinal) not in model.sessions:
                continue
            if last_fit is not None and (fit.every_days is None or index - last_fit < fit.every_days):
                continue
            last_fit = index
            span = day(fit.end).toordinal() + 1 - start if fit.end is not None else ordinal - start
            fit_work += min(span, fit.window_days or span) * width**2
            if fit_work > MAX_FIT_WORK:
                raise SimulationError(
                    "work_limit", node.location, "configured regression fits exceed work budget"
                )


def _column(series: TrainingSeries, start: int, today: int, start_day: int, observations, past):
    observed = observations[series.observed] if series.observed is not None else {}
    column = {i: observed[i] for i in range(start, min(today, start_day)) if i in observed}
    if series.simulated is not None:
        column.update((i, past[i - start_day][series.simulated]) for i in range(max(start, start_day), today))
    return column


def _fit(program: RegressionProgram, model: Model, ctx: Context, observations, location: str) -> FitResult:
    spec = program.spec
    today, first = ctx.today.toordinal(), model.start.toordinal()
    start = day(spec.fit.start).toordinal()
    if spec.fit.window_days is not None:
        start = max(start, today - spec.fit.window_days)
    end = day(spec.fit.end).toordinal() + 1 if spec.fit.end is not None else today
    columns = [_column(s, start, end, first, observations, ctx.past) for s in [spec.target, *spec.features]]
    dates = sorted(set.intersection(*(set(column) for column in columns)))
    if spec.fit.alignment == "exact" and any(len(c) != len(dates) for c in columns):
        raise SimulationError("unaligned_training", location, f"{ctx.today}: target and feature dates differ")
    if len(dates) < spec.fit.min_samples:
        raise SimulationError(
            "insufficient_training",
            location,
            f"{ctx.today}: need {spec.fit.min_samples} matched samples, got {len(dates)}",
        )
    if len(dates) > 20_000:
        raise SimulationError("work_limit", location, "training sample count exceeds 20000")
    try:
        with np.errstate(over="raise", invalid="raise", divide="raise"):
            design = np.array([[1.0, *(col[i] for col in columns[1:])] for i in dates])
            coeff, _, rank, singular = np.linalg.lstsq(design, [columns[0][i] for i in dates], rcond=None)
        if rank != design.shape[1] or singular[-1] <= singular[0] * 1e-12 or not np.isfinite(coeff).all():
            raise ValueError
    except (ArithmeticError, ValueError, np.linalg.LinAlgError):
        raise SimulationError(
            "invalid_fit", location, f"{ctx.today}: ill-conditioned or non-finite regression"
        ) from None
    measured = sum(i < first for i in dates)
    return FitResult(
        str(ctx.today),
        len(dates),
        measured,
        len(dates) - measured,
        float(coeff[0]),
        tuple(map(float, coeff[1:])),
    )


def _reduce(name: str, node: Node, ctx: Context, records: list[ContributionRecord]) -> tuple[float, float]:
    base = (
        node.program.evaluate(ctx)
        if node.program
        else (ctx.past[-1][name] if ctx.past else ctx.initial[name][-1])
    )
    changes = []
    for effect in node.effects:
        value = effect.program.evaluate(ctx)
        kind, direction = effect.spec.kind, effect.spec.direction
        if kind == "relative" and (not 0 <= value <= 1 or base < 0):
            raise SimulationError(
                "invalid_contribution",
                f"modules.{effect.module}.contributions.{name}",
                f"{ctx.today}: relative effect requires a fraction in [0,1] and nonnegative base",
            )
        absolute = value if kind == "absolute" else base * value * (-1 if direction == "decrease" else 1)
        changes.append(absolute)
        records.append(ContributionRecord(effect.module, name, kind, value, direction, absolute))
    try:
        return base, math.fsum([base, *changes])
    except OverflowError:
        raise SimulationError(
            "numeric_domain", node.location, f"{ctx.today}: contribution sum overflowed"
        ) from None


def simulate(specification_yaml: bytes, snapshot_json: bytes) -> SimulationResult:
    """Pure entry point: parses and validates bytes; no module code, providers or I/O."""
    model = compile_model(read_spec(specification_yaml))
    _check_work(model)
    snapshot = read_snapshot(snapshot_json)
    observations, fixed = _bind(model, snapshot)
    past: list[dict[str, Value]] = []
    results = []
    initial = model.spec.initial
    fits: dict[str, FitResult] = {}
    carry_age = 0
    for index in range(model.days):
        today = date.fromordinal(model.start.toordinal() + index)
        carry_age = 0 if today in model.sessions else carry_age + 1
        ctx = Context(today, past, {}, initial, fixed)
        records: list[ContributionRecord] = []
        bases: dict[str, float] = {}
        carried = []
        for name, node in model.nodes.items():
            field = model.spec.fields[name]
            if field.session_only and today not in model.sessions:
                if field.max_carry_days is not None and carry_age > field.max_carry_days:
                    raise SimulationError(
                        "stale_value", f"fields.{name}@{today}", "carry age exceeds max_carry_days"
                    )
                carried.append(name)
                value = past[-1][name] if past else initial[name][-1]
            elif node.driver is not None:
                value = model.driver_values[name].get(today, node.driver.default)
            elif node.regression is not None:
                interval = node.regression.spec.fit.every_days
                if name not in fits or (
                    interval is not None and (today - day(fits[name].day)).days >= interval
                ):
                    fits[name] = _fit(node.regression, model, ctx, observations, node.location)
                fitted = fits[name]
                try:
                    terms = [
                        coef * p.evaluate(ctx)
                        for coef, p in zip(fitted.coefficients, node.regression.predict, strict=True)
                    ]
                    if not all(map(math.isfinite, terms)):
                        raise OverflowError
                    value = math.fsum([fitted.intercept, *terms])
                except OverflowError:
                    raise SimulationError(
                        "numeric_domain", node.location, f"{today}: prediction overflowed"
                    ) from None
            elif node.effects:
                bases[name], value = _reduce(name, node, ctx, records)
            else:
                value = node.program.evaluate(ctx)
            ctx.current[name] = check_value(value, field, f"{node.location}@{today}")
        past.append(ctx.current)
        results.append(
            DailyResult(
                str(today),
                MappingProxyType(ctx.current),
                tuple(carried),
                MappingProxyType(bases),
                tuple(records),
                MappingProxyType(dict(fits)),
            )
        )
    return SimulationResult(
        snapshot.version,
        snapshot.cutoff,
        hashlib.sha256(snapshot_json).hexdigest(),
        hashlib.sha256(specification_yaml).hexdigest(),
        tuple(results),
        specification_yaml,
        snapshot_json,
    )
