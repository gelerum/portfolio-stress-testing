"""Constant-elasticity demand normalized to baseline consumption."""

from .contracts import Fields, SimulationModule


def quantity(base_consumption, price_ratio, elasticity):
    return base_consumption * price_ratio ** (-elasticity)


def _compute(inputs: Fields) -> Fields:
    return {
        "modeled_oil_demand": quantity(
            inputs["world_baseline_consumption"],
            inputs["brent_usd"] / inputs["base_brent_usd"],
            inputs["oil_demand_elasticity"],
        ),
    }


MODULE = SimulationModule(
    name="oil_demand",
    requires=("world_baseline_consumption", "brent_usd", "base_brent_usd", "oil_demand_elasticity"),
    provides=("modeled_oil_demand",),
    compute=_compute,
)
