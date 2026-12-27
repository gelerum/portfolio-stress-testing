"""Latest exact-version library candidates for scenario review tests."""

from functools import lru_cache

from scenario_runner import LIBRARY
from simulation_engine.documents import read_module


@lru_cache(maxsize=1)
def candidates():
    latest = {}
    for path in LIBRARY.glob("*.v*.yaml"):
        raw = path.read_bytes()
        module = read_module(raw)
        if module.id not in latest or module.version > latest[module.id][0]:
            latest[module.id] = (module.version, raw)
    return {key: item[1] for key, item in latest.items()}
