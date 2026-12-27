"""Static dimensional and type checks for the closed scalar expression language."""

import math
import operator
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date

from .contracts import Call, Const, Current, DataInput, FieldSpec, Past, SimulationError

Unit = tuple[tuple[str, int], ...]
Kind = Unit | None  # None is bool, () is dimensionless number.
Value = float | bool


def _combine(left: Unit, right: Unit, scale: int, location: str) -> Unit:
    powers = dict(left)
    for key, power in right:
        powers[key] = powers.get(key, 0) + power * scale
    if any(abs(power) > 32 for power in powers.values()):
        raise SimulationError("unit_limit", location, "unit exponent exceeds 32")
    return tuple(sorted((key, power) for key, power in powers.items() if power))


def parse_unit(label: str, location: str) -> Unit:
    if label == "1":
        return ()
    token = r"[A-Za-z][A-Za-z0-9_]*(?:\^-?[1-9][0-9]?)?"
    if not re.fullmatch(rf"{token}(?:[*/]{token})*", label):
        raise SimulationError("invalid_unit", location, "use 1 or unit symbols joined with * or /")
    result = ()
    parts = re.split(r"([*/])", "*" + label)
    for op, term in zip(parts[1::2], parts[2::2], strict=True):
        name, _, exponent = term.partition("^")
        result = _combine(result, ((name, int(exponent or 1)),), 1 if op == "*" else -1, location)
    return result


def field_kind(spec: FieldSpec | DataInput, location: str) -> Kind:
    return None if spec.kind == "bool" else parse_unit(spec.unit, location)


def check_value(value: Value, spec: FieldSpec, location: str) -> Value:
    if spec.kind == "bool":
        if type(value) is bool:
            return value
    elif type(value) is float and math.isfinite(value):
        if (spec.minimum is None or value >= spec.minimum) and (
            spec.maximum is None or value <= spec.maximum
        ):
            return value
        raise SimulationError("out_of_range", location, "value violates declared bounds")
    raise SimulationError("invalid_value", location, f"expected {spec.kind} (finite for numbers)")


@dataclass(slots=True)
class Context:
    today: date
    past: list[dict[str, Value]]
    current: dict[str, Value]
    initial: Mapping[str, list[Value]]
    observed: Mapping[tuple[str, int], Value]


@dataclass(frozen=True, slots=True)
class Program:
    kind: Kind
    current: frozenset[str]
    evaluate: Callable[[Context], Value]


_ARITHMETIC = {
    "add": operator.add,
    "subtract": operator.sub,
    "multiply": operator.mul,
    "divide": operator.truediv,
    "negate": operator.neg,
    "abs": abs,
    "fsum": lambda *values: math.fsum(values),
    "power": math.pow,
    "sqrt": math.sqrt,
    "log": math.log,
    "exp": math.exp,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "min": min,
    "max": max,
    "lt": operator.lt,
    "le": operator.le,
    "eq": operator.eq,
    "ge": operator.ge,
    "gt": operator.gt,
    "not": operator.not_,
}
_UNARY = {"negate", "abs", "sqrt", "log", "exp", "sin", "cos", "tan", "not"}


class ExpressionCompiler:
    def __init__(self, fields: Mapping[str, Kind], observed: Mapping[str, Kind]):
        self.fields = fields
        self.observed = observed
        self.lags: dict[str, int] = {}
        self.observations: set[tuple[str, int]] = set()
        self.nodes = 0

    def compile(self, expr, location: str, params: Mapping[str, Const]) -> Program:
        self.nodes += 1
        if isinstance(expr, Const):
            kind = None if type(expr.value) is bool else parse_unit(expr.unit, location)
            if kind is None and expr.unit != "1":
                raise SimulationError("type_mismatch", location, "a boolean has no units")
            return Program(kind, frozenset(), lambda _: expr.value)
        if isinstance(expr, Current):
            if expr.op == "param" and expr.name in params:
                return self.compile(params[expr.name], location, {})
            if expr.op == "current" and expr.name in self.fields:
                return Program(
                    self.fields[expr.name], frozenset({expr.name}), lambda ctx: ctx.current[expr.name]
                )
            raise SimulationError(
                "unknown_reference", location, f"undeclared {expr.op} reference {expr.name}"
            )
        if isinstance(expr, Past):
            key = expr.name, expr.days
            if expr.op == "observed" and expr.name in self.observed:
                self.observations.add(key)
                return Program(self.observed[expr.name], frozenset(), lambda ctx: ctx.observed[key])
            if expr.op == "lag" and expr.name in self.fields:
                self.lags[expr.name] = max(expr.days, self.lags.get(expr.name, 0))

                def lag(ctx):
                    index = len(ctx.past) - expr.days
                    return ctx.past[index][expr.name] if index >= 0 else ctx.initial[expr.name][index]

                return Program(self.fields[expr.name], frozenset(), lag)
            raise SimulationError(
                "unknown_reference", location, f"undeclared {expr.op} reference {expr.name}"
            )
        assert isinstance(expr, Call)
        return self._call(expr, location, params)

    def _call(self, expr: Call, location: str, params: Mapping[str, Const]) -> Program:
        op, count = expr.op, len(expr.args)
        if op in {"min", "max", "fsum", "and", "or"}:
            arity_ok = count >= 2
        else:
            arity_ok = count == (1 if op in _UNARY else 3 if op == "if" else 2)
        if not arity_ok:
            raise SimulationError("wrong_arity", location, f"wrong number of arguments for {op}")
        args = [self.compile(arg, f"{location}.args.{i}", params) for i, arg in enumerate(expr.args)]
        kinds = [arg.kind for arg in args]
        kind = self._infer(expr, kinds, location)

        def evaluate(ctx):
            if op == "if":
                return args[1 if args[0].evaluate(ctx) else 2].evaluate(ctx)
            if op == "and":
                return all(arg.evaluate(ctx) for arg in args)
            if op == "or":
                return any(arg.evaluate(ctx) for arg in args)
            try:
                answer = _ARITHMETIC[op](*(arg.evaluate(ctx) for arg in args))
                if type(answer) is float and not math.isfinite(answer):
                    raise ArithmeticError
                return answer
            except (ArithmeticError, ValueError) as exc:
                if isinstance(exc, SimulationError):
                    raise
                raise SimulationError(
                    "numeric_domain", location, f"{ctx.today}: invalid result for {op}"
                ) from None

        refs = frozenset().union(*(arg.current for arg in args))
        return Program(kind, refs, evaluate)

    @staticmethod
    def _infer(expr: Call, kinds: list[Kind], location: str) -> Kind:
        op, first = expr.op, kinds[0]

        def require(ok: bool):
            if not ok:
                raise SimulationError("type_mismatch", location, f"incompatible types or units for {op}")

        if op == "if":
            require(first is None and kinds[1] == kinds[2])
            return kinds[1]
        if op in {"and", "or", "not"}:
            require(all(kind is None for kind in kinds))
            return None
        if op == "eq":
            require(first == kinds[1])
            return None
        require(all(kind is not None for kind in kinds))
        if op in {"log", "exp", "sin", "cos", "tan"}:
            require(first == ())
            return ()
        if op == "sqrt":
            require(all(power % 2 == 0 for _, power in first))
            return tuple((key, power // 2) for key, power in first)
        if op in {"multiply", "divide"}:
            return _combine(first, kinds[1], 1 if op == "multiply" else -1, location)
        if op == "power":
            require(kinds[1] == ())
            if not first:
                return ()
            exponent = expr.args[1]
            require(
                isinstance(exponent, Const) and type(exponent.value) is float and exponent.value.is_integer()
            )
            return _combine((), first, int(exponent.value), location)
        require(all(kind == first for kind in kinds))
        return None if op in {"lt", "le", "ge", "gt"} else first
