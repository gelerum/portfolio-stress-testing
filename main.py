"""Example of an agent launching a portfolio stress test."""

from pprint import pprint

from t_simulation.simulation import simulate


def main() -> None:
    portfolio = [
        {"ticker": "SBER", "quantity": 1},
        {"ticker": "T", "quantity": 1},
        {"ticker": "NLMK", "quantity": 1},
        {"ticker": "SNGS", "quantity": 1},
        {"ticker": "GAZP", "quantity": 1},
        {"ticker": "SIBN", "quantity": 1},
        {"ticker": "LKOH", "quantity": 1},
        {"ticker": "TATN", "quantity": 1},
        {"ticker": "MTSS", "quantity": 1},
        {"ticker": "NVTK", "quantity": 1},
        {"ticker": "TRNFP", "quantity": 1},
        {"ticker": "YDEX", "quantity": 1},
        {"ticker": "SBMM", "quantity": 1},
    ]
    simulation_request = {
        "portfolio": portfolio,
        "portfolio_acquired_on": "2026-02-17",
        "start_date": "2026-02-24",
        "end_date": "2026-03-10",
        "scenario_name": "Полное перекрытие Ормузского пролива Ираном",
        "parameters": {
            "mode": "stress_test",
            "shock_start_date": "2026-02-28",
            "supply_flow_series": "eia.hormuz_oil_flow",
            "event": "full_closure",
            # Illustrative demand elasticity magnitude, pending calibration.
            "oil_demand_elasticity": 0.75,
        },
    }

    pprint(simulate(simulation_request))


if __name__ == "__main__":
    main()
