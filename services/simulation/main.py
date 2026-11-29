"""Демонстрационный запуск стресс-теста портфеля."""

import json
from argparse import ArgumentParser
from pathlib import Path
from pprint import pprint

from t_simulation.simulation import simulate


def demo_request() -> dict:
    """Возвращает запрос для демонстрационного сценария Ормузского пролива."""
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
    return {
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
            "oil_demand_elasticity": 0.5,
        },
    }


def main() -> None:
    """Запускает демонстрационный сценарий с необязательными снимками."""
    parser = ArgumentParser(description="Стресс-тест Ормузского пролива.")
    parser.add_argument("--snapshot", type=Path, help="Исходный снимок Market Data в JSON.")
    parser.add_argument("--evaluation-snapshot", type=Path, help="Снимок с фактическими данными для сравнения.")
    args = parser.parse_args()
    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8")) if args.snapshot else None
    evaluation = json.loads(args.evaluation_snapshot.read_text(encoding="utf-8")) if args.evaluation_snapshot else None
    pprint(simulate(demo_request(), snapshot=snapshot, evaluation_snapshot=evaluation))


if __name__ == "__main__":
    main()
