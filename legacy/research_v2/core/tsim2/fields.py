"""Field registry: every value flowing through the plan has a name, unit, kind and check.

Scenario parameters are fields too, so their admissible ranges are declared in
one place and can be read by an agent that chooses parameters.
"""

import math
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable


class FieldError(ValueError):
    pass


@dataclass(frozen=True)
class Field:
    name: str
    unit: str
    kind: str                 # number | bool | date | prices | records | calibration | positions
    doc: str
    low: float | None = None  # inclusive bounds for numbers
    high: float | None = None
    low_open: bool = False    # True → strict inequality at `low`
    check: Callable[[Any], str | None] | None = None

    def validate(self, value, where=""):
        problem = _KINDS[self.kind](value)
        if problem is None and self.kind == "number":
            if self.low is not None and (value < self.low or (self.low_open and value == self.low)):
                problem = f"ниже допустимого {'>' if self.low_open else '≥'} {self.low}"
            elif self.high is not None and value > self.high:
                problem = f"выше допустимого ≤ {self.high}"
        if problem is None and self.check is not None:
            problem = self.check(value)
        if problem:
            raise FieldError(f"{where}{self.name} = {value!r} [{self.unit}]: {problem}.")
        return value


def _number(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return "ожидалось конечное число"


def _prices(v):
    if not isinstance(v, dict) or not v:
        return "ожидался непустой словарь тикер → цена"
    bad = [k for k, x in v.items() if _number(x) or x <= 0]
    return f"неположительные или нечисловые цены: {bad}" if bad else None


def _returns(v):
    if not isinstance(v, dict):
        return "ожидался словарь тикер → доходность"
    bad = [k for k, x in v.items() if _number(x) or x <= -1]
    return f"доходность ≤ −100%: {bad}" if bad else None


_KINDS = {
    "number": _number,
    "bool": lambda v: None if isinstance(v, bool) else "ожидалось bool",
    "date": lambda v: None if isinstance(v, date) else "ожидалась дата",
    "prices": _prices,
    "returns": _returns,
    "records": lambda v: None if isinstance(v, list) else "ожидался список записей",
    "calibration": lambda v: None if isinstance(v, dict) and all(
        {"alpha", "beta_oil"} <= set(m) for m in v.values()) else "ожидались alpha/beta_oil по тикерам",
    "positions": lambda v: None if isinstance(v, list) and v and all(
        isinstance(p.get("quantity"), (int, float)) and p["quantity"] > 0 for p in v)
        else "ожидались позиции с положительным quantity",
}

REGISTRY: dict[str, Field] = {}


def register(*fields: Field):
    for f in fields:
        if f.name in REGISTRY and REGISTRY[f.name] != f:
            raise FieldError(f"Поле {f.name} уже зарегистрировано с другим описанием.")
        if f.kind not in _KINDS:
            raise FieldError(f"Поле {f.name}: неизвестный тип {f.kind}.")
        REGISTRY[f.name] = f


def get(name) -> Field:
    try:
        return REGISTRY[name]
    except KeyError:
        raise FieldError(f"Поле {name} не зарегистрировано в реестре.") from None


N = "number"
register(
    # clock
    Field("date", "date", "date", "Календарный день шага"),
    Field("valuation_step", "bool", "bool", "В этот день есть торговая сессия и цены пересчитываются"),
    # scenario parameters (ranges are part of the contract)
    Field("oil_demand_elasticity", "1", N, "Модуль ценовой эластичности спроса на нефть (ε в P=P0·r^(−1/ε))",
          low=0.05, high=2.0),
    # event drivers
    Field("closure_fraction", "1", N, "Доля перекрытого потока через Ормуз", low=0.0, high=1.0),
    Field("compensation_mbd", "mb/d", N, "Дополнительное предложение: обходные трубы, запасы, ОПЕК+", low=0.0, high=30.0),
    # oil block
    Field("world_baseline_supply", "mb/d", N, "Мировое предложение до шока", low=0.0, low_open=True),
    Field("world_baseline_consumption", "mb/d", N, "Мировое потребление до шока", low=0.0, low_open=True),
    Field("baseline_hormuz_flow", "mb/d", N, "Поток через Ормуз до шока", low=0.0),
    Field("gross_supply_loss", "mb/d", N, "Валовая потеря предложения", low=0.0),
    Field("supply_compensation", "mb/d", N, "Учтённая компенсация (не больше потери)", low=0.0),
    Field("available_oil_supply", "mb/d", N, "Доступное предложение", low=0.0, low_open=True),
    Field("supply_ratio", "1", N, "Доступное / базовое предложение", low=0.0, high=1.0, low_open=True),
    Field("base_brent_usd", "USD/bbl", N, "Brent на дату оценки", low=0.0, low_open=True),
    Field("brent_usd", "USD/bbl", N, "Модельный Brent", low=0.0, low_open=True),
    Field("brent_daily_return", "1", N, "Изменение модельного Brent за шаг", low=-1.0, low_open=True),
    Field("modeled_oil_demand", "mb/d", N, "Спрос при модельной цене", low=0.0, low_open=True),
    Field("brent_mark_usd", "USD/bbl", N, "Brent на последней торговой сессии MOEX", low=0.0, low_open=True),
    Field("brent_return_for_assets", "1", N, "Изменение Brent с прошлой сессии, применяемое к акциям",
          low=-1.0, low_open=True),
    # equity / portfolio
    Field("calibration", "-", "calibration", "Параметры линейной реакции бумаг на Brent"),
    Field("positions", "-", "positions", "Позиции портфеля"),
    Field("starting_asset_prices", "RUB", "prices", "Цены на дату оценки"),
    Field("asset_prices", "RUB", "prices", "Модельные цены бумаг"),
    Field("asset_daily_returns", "1", "returns", "Доходности бумаг за шаг"),
    Field("starting_portfolio_rub", "RUB", N, "Стоимость портфеля на дату оценки", low=0.0, low_open=True),
    Field("portfolio_rub", "RUB", N, "Модельная стоимость портфеля", low=0.0, low_open=True),
    Field("portfolio_daily_pnl_rub", "RUB", N, "P&L за шаг"),
    Field("portfolio_pnl_rub", "RUB", N, "P&L с даты оценки"),
    Field("position_valuations", "-", "records", "Оценка по позициям"),
)
