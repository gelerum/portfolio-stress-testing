"""List historical cases or compare an independently produced price forecast with v1 checkpoints."""

import argparse
import json
import math
from pathlib import Path


DATA = Path(__file__).with_name("v1")


def compare(scenario, observed, forecast):
    for key in ("id", "as_of", "instrument", "unit"):
        if forecast.get(key) != scenario[key]:
            raise ValueError(f"forecast must match the scenario's {key}")
    if observed["window"] != "dated":
        raise ValueError("the PDF gives an approximate window; verify the endpoints before comparison")
    prices = forecast.get("prices")
    checkpoints = observed["prices"]
    if not isinstance(prices, dict):
        raise ValueError("expected prices keyed by ISO date")
    initial_day, initial_price = checkpoints[0]
    comparison = []
    for day, actual in checkpoints:
        value = prices.get(day)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"expected a finite positive forecast price for {day}")
        predicted_return = (value / prices[initial_day] - 1) * 100
        if not math.isfinite(predicted_return):
            raise ValueError(f"forecast return out of range on {day}")
        actual_return = (actual / initial_price - 1) * 100
        comparison.append({"date": day, "observed_price": actual, "forecast_price": value,
                           "observed_return_pct": actual_return, "forecast_return_pct": predicted_return,
                           "error_percentage_points": predicted_return - actual_return})
    return {"id": scenario["id"], "source": observed["source"], "independently_verified": False,
            "checkpoints": comparison}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--forecast", type=Path, help="JSON forecast with id, as_of, instrument, unit and prices")
    args = parser.parse_args()
    scenarios = {item["id"]: item for item in json.loads((DATA / "scenarios.json").read_bytes())}
    observations = json.loads((DATA / "observations.json").read_bytes())
    if args.forecast is None:
        for key, scenario in scenarios.items():
            print(f'{scenario["document_number"]:02d} {key} | {scenario["instrument"]} | {observations[key]["window"]}')
        return
    try:
        forecast = json.loads(args.forecast.read_bytes())
        if not isinstance(forecast, dict) or not isinstance(forecast.get("id"), str) or forecast["id"] not in scenarios:
            raise ValueError("expected a forecast with a known scenario id")
        key = forecast["id"]
        report = compare(scenarios[key], observations[key], forecast)
    except (OSError, ValueError, OverflowError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
