"""Version-one document contracts. Only the loaders construct these models."""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, model_validator


class SimulationError(ValueError):
    def __init__(self, code: str, location: str, message: str):
        self.code, self.location, self.message = code, location, message
        super().__init__(f"{code} at {location}: {message}")


def number(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("expected a finite number")
    return value


def day(value: str) -> date:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("expected YYYY-MM-DD")
    return date.fromisoformat(value)


def instant(value: str) -> datetime:
    pattern = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    if not re.fullmatch(pattern + r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value):
        raise ValueError("expected an ISO timestamp with explicit offset")
    return datetime.fromisoformat(value)


def check_day(value: str) -> str:
    day(value)
    return value


Name = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$", max_length=64)]
Day = Annotated[str, AfterValidator(check_day)]
Number = Annotated[float, AfterValidator(number)]
Scalar = StrictBool | Number


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, validate_default=True)


class FieldSpec(Strict):
    kind: Literal["number", "bool"]
    unit: str = Field(default="1", max_length=96)
    minimum: Number | None = None
    maximum: Number | None = None
    session_only: bool = False
    max_carry_days: int | None = Field(default=None, ge=0, le=3660)

    @model_validator(mode="after")
    def limits(self):
        if self.max_carry_days is not None and not self.session_only:
            raise ValueError("max_carry_days requires session_only")
        if self.kind == "bool" and (self.unit != "1" or self.minimum is not None or self.maximum is not None):
            raise ValueError("bool does not have a unit or numeric bounds")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("minimum exceeds maximum")
        return self


class Const(Strict):
    op: Literal["literal"]
    value: Scalar
    unit: str = Field(default="1", max_length=96)


class Current(Strict):
    op: Literal["current", "param"]
    name: Name


class Past(Strict):
    op: Literal["lag", "observed"]
    name: Name
    days: int = Field(ge=1, le=200_000)


class Call(Strict):
    op: Literal[
        "add",
        "subtract",
        "multiply",
        "divide",
        "negate",
        "abs",
        "fsum",
        "power",
        "sqrt",
        "log",
        "exp",
        "sin",
        "cos",
        "tan",
        "min",
        "max",
        "lt",
        "le",
        "eq",
        "ge",
        "gt",
        "and",
        "or",
        "not",
        "if",
    ]
    args: list[Expr] = Field(min_length=1, max_length=32)


Expr = Annotated[Const | Current | Past | Call, Field(discriminator="op")]
Call.model_rebuild()


class Period(Strict):
    start: Day
    end: Day
    value: Scalar


class Driver(Strict):
    default: Scalar
    periods: list[Period] = Field(default_factory=list, max_length=1000)


class Timeline(Strict):
    start: Day
    end: Day
    sessions: list[Day] | None = Field(default=None, max_length=3660)


class Contribution(Strict):
    kind: Literal["absolute", "relative"]
    direction: Literal["increase", "decrease"] | None = None
    value: Expr

    @model_validator(mode="after")
    def check_direction(self):
        if (self.direction is not None) != (self.kind == "relative"):
            raise ValueError("direction is required for relative contributions and forbidden for absolute")
        return self


class Reducer(Strict):
    mode: Literal["baseline", "previous"]
    base: Expr | None = None

    @model_validator(mode="after")
    def check_base(self):
        if (self.base is not None) != (self.mode == "baseline"):
            raise ValueError("baseline mode requires a base expression; previous mode forbids one")
        return self


class TrainingSeries(Strict):
    observed: Name | None = None
    simulated: Name | None = None

    @model_validator(mode="after")
    def source(self):
        if self.observed is None and self.simulated is None:
            raise ValueError("at least one training source is required")
        return self


class Fit(Strict):
    start: Day
    end: Day | None = None
    window_days: int | None = Field(default=None, ge=1, le=200_000)
    every_days: int | None = Field(default=None, ge=1, le=3660)
    min_samples: int = Field(ge=1, le=20_000)
    alignment: Literal["exact", "intersection"] = "exact"


class Regression(Strict):
    op: Literal["linear_regression"]
    target: TrainingSeries
    features: list[TrainingSeries] = Field(max_length=12)
    predict: list[Expr] = Field(max_length=12)
    fit: Fit


class DataInput(Strict):
    dataset: Name
    kind: Literal["number", "bool"]
    unit: str = Field(max_length=96)

    @model_validator(mode="after")
    def boolean_unit(self):
        if self.kind == "bool" and self.unit != "1":
            raise ValueError("bool does not have a unit")
        return self


class Module(Strict):
    inputs: dict[Name, DataInput] | None = Field(default=None, max_length=128)
    parameters: dict[Name, Const] = Field(default_factory=dict, max_length=64)
    outputs: dict[Name, Annotated[Expr | Regression, Field(discriminator="op")]] = Field(
        default_factory=dict, max_length=64
    )
    contributions: dict[Name, Contribution] = Field(default_factory=dict, max_length=64)

    def external_references(self) -> set[str]:
        names = set()
        pending = [*self.outputs.values(), *(effect.value for effect in self.contributions.values())]
        while pending:
            expr = pending.pop()
            if isinstance(expr, Call):
                pending.extend(expr.args)
            elif isinstance(expr, Past) and expr.op == "observed":
                names.add(expr.name)
            elif isinstance(expr, Regression):
                pending.extend(expr.predict)
                names.update(s.observed for s in [expr.target, *expr.features] if s.observed is not None)
        return names

    @model_validator(mode="after")
    def validate_inputs(self):
        if self.inputs is not None:
            used = self.external_references()
            missing, unused = used - self.inputs.keys(), self.inputs.keys() - used
            if missing or unused:
                raise ValueError(
                    f"inputs must match observed references: missing={sorted(missing)}, unused={sorted(unused)}"
                )
        return self


class ModuleDocument(Strict):
    schema_version: Literal["1"]
    id: Name
    version: int = Field(ge=1, le=2_147_483_647)
    definition: Module

    @model_validator(mode="after")
    def require_declared_inputs(self):
        if self.definition.inputs is None and self.definition.external_references():
            raise ValueError("registered modules must declare external inputs")
        return self


class Specification(Strict):
    schema_version: Literal["1"]
    timeline: Timeline
    fields: dict[Name, FieldSpec] = Field(min_length=1, max_length=256)
    observed: dict[Name, FieldSpec] = Field(default_factory=dict, max_length=128)
    drivers: dict[Name, Driver] = Field(default_factory=dict, max_length=256)
    initial: dict[Name, list[Scalar]] = Field(default_factory=dict, max_length=256)
    reducers: dict[Name, Reducer] = Field(default_factory=dict, max_length=256)
    modules: dict[Name, Module] = Field(min_length=1, max_length=128)


class Observation(Strict):
    day: Day
    available_at: str = Field(max_length=40)
    revision: str = Field(min_length=1, max_length=128)
    value: Scalar

    @model_validator(mode="after")
    def availability(self):
        instant(self.available_at)
        return self


class Series(Strict):
    dataset: Name | None = None
    source: str = Field(min_length=1, max_length=256)
    unit: str = Field(max_length=96)
    rows: list[Observation] = Field(min_length=1, max_length=50_000)


class Snapshot(Strict):
    schema_version: Literal["1"]
    version: str = Field(min_length=1, max_length=128)
    cutoff: str = Field(max_length=40)
    series: dict[Name, Series] = Field(max_length=128)

    @model_validator(mode="after")
    def validate_cutoff(self):
        instant(self.cutoff)
        return self
