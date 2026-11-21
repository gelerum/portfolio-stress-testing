"""Translate a complete transit disruption to available oil supply."""

from .contracts import Fields, SimulationModule


def evaluate(world_supply, hormuz_flow, closure_active):
    scenario_flow = 0.0 if closure_active else hormuz_flow
    gross_loss = hormuz_flow - scenario_flow
    # MVP branch assumes zero incremental compensation.
    compensation = 0.0
    available = world_supply - gross_loss + compensation
    if not 0 < available <= world_supply:
        raise ValueError("Доступное мировое предложение должно быть положительным.")
    return {
        "hormuz_baseline_flow": hormuz_flow,
        "hormuz_scenario_flow": scenario_flow,
        "gross_supply_loss": gross_loss,
        "supply_compensation": compensation,
        "available_oil_supply": available,
        "supply_ratio": available / world_supply,
    }


def _compute(inputs: Fields) -> Fields:
    return evaluate(
        inputs["world_baseline_supply"],
        inputs["baseline_hormuz_flow"],
        inputs["closure_active"],
    )


MODULE = SimulationModule(
    name="oil_supply",
    requires=("world_baseline_supply", "baseline_hormuz_flow", "closure_active"),
    provides=(
        "hormuz_baseline_flow", "hormuz_scenario_flow", "gross_supply_loss",
        "supply_compensation", "available_oil_supply", "supply_ratio",
    ),
    compute=_compute,
)
