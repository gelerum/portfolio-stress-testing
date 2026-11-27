"""Scenario as validated data: portfolio, dates, parameters, branches of events.

Example (JSON):
{
  "name": "Перекрытие Ормуза",
  "portfolio": [{"ticker": "SBER", "quantity": 1}],
  "portfolio_acquired_on": "2026-02-17", "start_date": "2026-02-24", "end_date": "2026-03-10",
  "parameters": {"oil_demand_elasticity": 0.5},
  "branches": {
    "base": [],
    "stress": [{"type": "strait_closure", "start": "2026-02-28",
                "closure_fraction": 1.0, "compensation_mbd": 0.0}]
  }
}
"""

import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import fields


class ScenarioError(ValueError):
    pass


@dataclass(frozen=True)
class EventType:
    name: str
    doc: str
    drivers: dict           # driver field -> default value when the event is active
    idle: dict              # driver field -> value when no event of this type is active


EVENT_TYPES = {
    "strait_closure": EventType(
        "strait_closure", "Перекрытие пролива: доля потока и компенсация, действует с start по end включительно",
        drivers={"closure_fraction": 1.0, "compensation_mbd": 0.0},
        idle={"closure_fraction": 0.0, "compensation_mbd": 0.0}),
}
PARAMETERS = ("oil_demand_elasticity",)
HISTORY_START = date(2024, 1, 1)
BRANCH_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
RESERVED_BRANCHES = {"starting", "actual", "estimated_purchase"}


def _check_registry():
    owner = {}
    for et in EVENT_TYPES.values():
        if et.drivers.keys() != et.idle.keys():
            raise ScenarioError(f"Тип {et.name}: drivers и idle должны задавать одни и те же поля.")
        for f in et.drivers:
            if f in owner:
                raise ScenarioError(f"Поле {f} задают два типа событий: {owner[f]} и {et.name}.")
            owner[f] = et.name
            fields.get(f).validate(et.drivers[f], f"{et.name}.drivers.")
            fields.get(f).validate(et.idle[f], f"{et.name}.idle.")


_check_registry()


def loads(text: str) -> dict:
    """json.loads that rejects duplicate keys and NaN/Infinity."""
    def pairs(items):
        keys = [k for k, _ in items]
        dup = {k for k in keys if keys.count(k) > 1}
        if dup:
            raise ScenarioError(f"Повторяющиеся ключи: {sorted(dup)}.")
        return dict(items)

    def constant(name):
        raise ScenarioError(f"Недопустимое число {name}.")
    return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)


@dataclass(frozen=True)
class Event:
    type: str
    start: date
    end: date | None
    values: dict

    def active(self, day):
        return self.start <= day and (self.end is None or day <= self.end)


@dataclass(frozen=True)
class Scenario:
    name: str
    positions: tuple
    acquired_on: date
    start: date
    end: date
    parameters: dict
    branches: dict = field(default_factory=dict)   # name -> tuple[Event]

    @property
    def tickers(self):
        return [p["ticker"] for p in self.positions]

    def days(self):
        return [self.start + timedelta(days=k) for k in range((self.end - self.start).days + 1)]

    def drivers(self, branch, day):
        """Exogenous event-driver fields for a branch on a day."""
        values = {}
        for et in EVENT_TYPES.values():
            values.update(et.idle)
        for ev in self.branches[branch]:
            if ev.active(day):
                values.update(ev.values)
        return values

    @staticmethod
    def driver_fields():
        return sorted({f for et in EVENT_TYPES.values() for f in et.idle})


def _keys(obj, allowed, required, where):
    if not isinstance(obj, dict):
        raise ScenarioError(f"{where}: ожидался объект.")
    extra = obj.keys() - allowed
    missing = required - obj.keys()
    if extra or missing:
        raise ScenarioError(f"{where}: лишние ключи {sorted(extra)}, отсутствуют {sorted(missing)}.")


def _date(value, where):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ScenarioError(f"{where}: ожидалась дата ГГГГ-ММ-ДД, получено {value!r}.") from None


def parse(data: dict) -> Scenario:
    top = {"name", "portfolio", "portfolio_acquired_on", "start_date", "end_date", "parameters", "branches"}
    _keys(data, top, top, "Сценарий")
    if not isinstance(data["name"], str) or not data["name"].strip():
        raise ScenarioError("name должно быть непустой строкой.")
    acquired = _date(data["portfolio_acquired_on"], "portfolio_acquired_on")
    start, end = _date(data["start_date"], "start_date"), _date(data["end_date"], "end_date")
    if not HISTORY_START < acquired <= start < end:
        raise ScenarioError("Нужно: 2024-01-01 < дата покупки ≤ дата оценки < дата окончания.")

    positions, seen = [], set()
    if not isinstance(data["portfolio"], list) or not data["portfolio"]:
        raise ScenarioError("Портфель должен быть непустым списком.")
    for k, p in enumerate(data["portfolio"]):
        _keys(p, {"ticker", "quantity"}, {"ticker", "quantity"}, f"portfolio[{k}]")
        if not isinstance(p["ticker"], str) or not re.fullmatch(r"[A-Z0-9]{1,12}", p["ticker"]):
            raise ScenarioError(f"portfolio[{k}].ticker: ожидался тикер вида LKOH.")
        if p["ticker"] in seen:
            raise ScenarioError(f"Тикер {p['ticker']} встречается дважды.")
        q = p["quantity"]
        if isinstance(q, bool) or not isinstance(q, (int, float)) or not math.isfinite(q) or q <= 0:
            raise ScenarioError(f"portfolio[{k}].quantity должно быть положительным числом.")
        seen.add(p["ticker"])
        positions.append({"ticker": p["ticker"], "quantity": p["quantity"]})

    params = data["parameters"]
    _keys(params, set(PARAMETERS), set(PARAMETERS), "parameters")
    for name, value in params.items():
        try:
            fields.get(name).validate(value, "parameters.")
        except fields.FieldError as error:
            raise ScenarioError(str(error)) from None

    branches = {}
    if not isinstance(data["branches"], dict) or not data["branches"]:
        raise ScenarioError("Нужна хотя бы одна ветка.")
    for bname, events in data["branches"].items():
        if not BRANCH_NAME.fullmatch(bname) or bname in RESERVED_BRANCHES:
            raise ScenarioError(f"Имя ветки {bname!r}: нужно [a-z][a-z0-9_]*, не из {sorted(RESERVED_BRANCHES)}.")
        if not isinstance(events, list):
            raise ScenarioError(f"Ветка {bname}: ожидался список событий.")
        parsed = []
        for k, ev in enumerate(events):
            where = f"branches.{bname}[{k}]"
            kind = ev.get("type") if isinstance(ev, dict) else None
            et = EVENT_TYPES.get(kind) if isinstance(kind, str) else None
            if et is None:
                raise ScenarioError(f"{where}: неизвестный тип события; доступны {sorted(EVENT_TYPES)}.")
            _keys(ev, {"type", "start", "end", *et.drivers}, {"type", "start"}, where)
            ev_start = _date(ev["start"], f"{where}.start")
            ev_end = _date(ev["end"], f"{where}.end") if ev.get("end") is not None else None
            if not start < ev_start <= end or (ev_end is not None and ev_end < ev_start):
                raise ScenarioError(f"{where}: событие должно начинаться после даты оценки и в пределах прогона.")
            values = {f: ev.get(f, default) for f, default in et.drivers.items()}
            for f, v in values.items():
                try:
                    fields.get(f).validate(v, f"{where}.")
                except fields.FieldError as error:
                    raise ScenarioError(str(error)) from None
            event = Event(et.name, ev_start, ev_end, values)
            for other in parsed:
                if other.type == event.type and _overlap(other, event):
                    raise ScenarioError(f"{where}: пересекается с другим событием {event.type} в этой ветке.")
            parsed.append(event)
        branches[bname] = tuple(parsed)
    return Scenario(data["name"], tuple(positions), acquired, start, end, dict(params), branches)


def _overlap(a, b):
    a_end, b_end = a.end or date.max, b.end or date.max
    return a.start <= b_end and b.start <= a_end
