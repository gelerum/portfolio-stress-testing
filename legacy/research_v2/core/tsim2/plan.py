"""Modules and the strict plan compiler.

A module declares current-step inputs (`requires`), previous-step state
(`lagged`) and outputs (`provides`). The compiler rejects a plan before any
computation if a field is unregistered, has two producers, is missing, forms a
same-step cycle, or is lagged without an initial value. At run time every
output is checked against the field registry.
"""

import copy
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from typing import Any, Callable, Mapping

from . import fields


class PlanError(ValueError):
    pass


@dataclass(frozen=True)
class Module:
    name: str
    version: str
    requires: tuple[str, ...]
    provides: tuple[str, ...]
    compute: Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]]
    lagged: tuple[str, ...] = ()
    doc: str = ""

    def describe(self):
        return {"name": self.name, "version": self.version, "requires": list(self.requires),
                "lagged": list(self.lagged), "provides": list(self.provides), "doc": self.doc}


class Plan:
    """Compiled, validated execution order."""

    def __init__(self, modules, static, step, initial):
        """
        static:  fields constant over a run (parameters, calibration, references)
        step:    exogenous fields supplied each step (calendar, event drivers)
        initial: fields whose value at t = −1 seeds lagged state
        """
        self.static, self.step, self.initial = frozenset(static), frozenset(step), frozenset(initial)
        exogenous = self.static | self.step
        if self.static & self.step:
            raise PlanError(f"Поля одновременно static и step: {sorted(self.static & self.step)}.")
        for name in exogenous | self.initial:
            fields.get(name)

        by_name, producers = {}, {}
        for m in modules:
            if m.name in by_name:
                raise PlanError(f"Повторное имя модуля: {m.name}.")
            by_name[m.name] = m
            for f in (*m.requires, *m.lagged, *m.provides):
                fields.get(f)
            for f in m.provides:
                if f in producers or f in exogenous:
                    owner = producers.get(f, "входы прогона")
                    raise PlanError(f"Поле {f}: несколько источников ({owner} и {m.name}).")
                producers[f] = m.name

        graph = TopologicalSorter()
        for m in by_name.values():
            upstream = []
            for f in m.requires:
                if f in producers:
                    upstream.append(producers[f])
                elif f not in exogenous:
                    raise PlanError(f"Модулю {m.name} не хватает поля {f}.")
            for f in m.lagged:
                if f not in producers:
                    raise PlanError(f"Модуль {m.name}: лаговое поле {f} не производится модулями плана "
                                    f"(для постоянных входов лаг не нужен).")
                if f not in self.initial:
                    raise PlanError(f"Модуль {m.name}: для лагового поля {f} нет начального значения.")
            graph.add(m.name, *upstream)
        try:
            self.modules = tuple(by_name[n] for n in graph.static_order())
        except CycleError as error:
            raise PlanError(f"Цикл зависимостей модулей: {' → '.join(error.args[1])}.") from None
        self.producers = producers
        unused_initial = self.initial - {f for m in self.modules for f in m.lagged}
        if unused_initial:
            raise PlanError(f"Начальные значения без лаговых потребителей: {sorted(unused_initial)}.")

    def describe(self):
        return {"order": [m.describe() for m in self.modules], "static": sorted(self.static),
                "step": sorted(self.step), "initial": sorted(self.initial)}

    @staticmethod
    def check_values(values: Mapping[str, Any], names, where):
        missing = set(names) - values.keys()
        extra = values.keys() - set(names)
        if missing or extra:
            raise PlanError(f"{where}: отсутствуют {sorted(missing)}, лишние {sorted(extra)}.")
        for name in names:
            fields.get(name).validate(values[name], f"{where}: ")

    def step_once(self, static, step_values, previous):
        """Run all modules for one step. `previous` holds last step's produced fields.

        Modules receive deep copies of exactly the declared fields, so they can
        neither read undeclared fields nor mutate shared state across branches.
        """
        state = {**static, **step_values}
        for m in self.modules:
            inputs = copy.deepcopy({f: state[f] for f in m.requires})
            prev = copy.deepcopy({f: previous[f] for f in m.lagged})
            out = m.compute(inputs, prev)
            if set(out) != set(m.provides):
                raise PlanError(f"Модуль {m.name} нарушил контракт: отсутствуют "
                                f"{sorted(set(m.provides) - set(out))}, лишние {sorted(set(out) - set(m.provides))}.")
            for f in m.provides:
                fields.get(f).validate(out[f], f"{m.name}: ")
            state.update(out)
        return state
