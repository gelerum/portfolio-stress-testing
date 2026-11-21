"""Contracts and dependency ordering for daily simulation modules."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from typing import Any


type Fields = Mapping[str, Any]


@dataclass(frozen=True)
class SimulationModule:
    name: str
    requires: tuple[str, ...]
    provides: tuple[str, ...]
    compute: Callable[[Fields], Fields]


class ModulePlan:
    def __init__(self, modules: Iterable[SimulationModule], inputs: Iterable[str]):
        self.inputs = frozenset(inputs)
        by_name: dict[str, SimulationModule] = {}
        producers: dict[str, str] = {}
        for module in modules:
            if module.name in by_name:
                raise ValueError(f"Повторное имя модуля: {module.name}.")
            by_name[module.name] = module
            for field in module.provides:
                if field in producers or field in self.inputs:
                    raise ValueError(f"Поле {field} имеет несколько источников.")
                producers[field] = module.name

        dependencies = TopologicalSorter()
        for module in by_name.values():
            upstream = []
            for field in module.requires:
                if field in producers:
                    upstream.append(producers[field])
                elif field not in self.inputs:
                    raise ValueError(f"Модулю {module.name} не хватает поля {field}.")
            dependencies.add(module.name, *upstream)

        try:
            self.modules = tuple(by_name[name] for name in dependencies.static_order())
        except CycleError as error:
            cycle = " → ".join(error.args[1])
            raise ValueError(f"Цикл зависимостей модулей: {cycle}.") from None

    def compute(self, inputs: Fields) -> dict[str, Any]:
        state = dict(inputs)
        missing = self.inputs - state.keys()
        unexpected = state.keys() - self.inputs
        if missing or unexpected:
            raise ValueError(
                f"Некорректные входы прогона: отсутствуют {sorted(missing)}, "
                f"лишние {sorted(unexpected)}."
            )
        for module in self.modules:
            outputs = module.compute({field: state[field] for field in module.requires})
            expected = set(module.provides)
            if outputs.keys() != expected:
                raise ValueError(
                    f"Модуль {module.name} нарушил контракт: "
                    f"отсутствуют {sorted(expected - outputs.keys())}, "
                    f"лишние {sorted(outputs.keys() - expected)}."
                )
            state.update(outputs)
        return state
