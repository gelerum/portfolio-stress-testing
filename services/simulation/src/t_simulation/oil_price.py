"""Calculate the Brent price that clears the normalized oil market."""

from .contracts import Fields, SimulationModule


def equilibrium_price(base_price, supply_ratio, elasticity):
    if elasticity <= 0 or supply_ratio <= 0:
        raise ValueError("Эластичность и доля предложения должны быть положительными.")
    return base_price * supply_ratio ** (-1 / elasticity)


def _compute(inputs: Fields) -> Fields:
    price = equilibrium_price(
        inputs["base_brent_usd"], inputs["supply_ratio"], inputs["oil_demand_elasticity"]
    )
    return {
        "brent_usd": price,
        "brent_daily_return": price / inputs["previous_brent_usd"] - 1,
    }


MODULE = SimulationModule(
    name="oil_price",
    requires=("base_brent_usd", "supply_ratio", "oil_demand_elasticity", "previous_brent_usd"),
    provides=("brent_usd", "brent_daily_return"),
    compute=_compute,
)
