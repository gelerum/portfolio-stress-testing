"""Independent tests for the equity_price_level role, policy v1.

Only position identifiers are parameterized. Builder does not provide any inputs,
assertions, or financial assumptions for these synthetic tests.
"""

import json
import re

from regional_fixture import END, START

ROLE = "equity_price_level"


def suite_for(definition):
    outputs = definition["outputs"]
    if (not 1 <= len(outputs) <= 4 or definition.get("inputs") or definition.get("contributions")
            or any(not re.fullmatch(r"asset_price_[A-Z][A-Z0-9_]{0,23}", name) for name in outputs)):
        return None
    suite = {"id": ROLE, "version": 1, "fixture": "regional_asof_v1",
             "contract": "Direct hypothetical price = starting price times ratio; no feedback, history or compounding.",
             "test_observations": {}, "test_drivers": {}, "test_outputs": {}, "cases": []}
    for i, (name, expression) in enumerate(sorted(outputs.items())):
        ticker = name.removeprefix("asset_price_")
        mark, ratio = f"starting_asset_price_{ticker}", f"equity_price_ratio_{ticker}"
        product = [{"op": "current", "name": name} for name in (mark, ratio)]
        if expression not in ({"op": "multiply", "args": product}, {"op": "multiply", "args": product[::-1]}):
            return None
        base = 320 + i * 57
        suite["test_drivers"][mark] = {"field": {"unit": "RUB/share", "minimum": 0.01, "maximum": 1e9}, "base": base}
        suite["test_drivers"][ratio] = {"field": {"unit": "1", "minimum": 0.5, "maximum": 1.5}, "base": 1, "stress": 0.9}
        suite["test_outputs"][name] = {"unit": "RUB/share", "minimum": 0.005, "maximum": 1.5e9}
        for label, inputs, first, second in (
                ("neutral_then_drop", {}, base, base * 0.9),
                ("rise_then_drop", {mark: 240, ratio: 1.25}, 300, 216),
                ("minimum_mark", {mark: 0.01, ratio: 0.5}, 0.005, 0.009)):
            suite["cases"].append({"name": label + "_" + ticker, "field": name, "driver_values": inputs,
                                   "expected": {"series": {START: first, END: second}}})
        suite["cases"].append({"name": "reject_ratio_outside_contract_" + ticker, "driver_values": {ratio: 0.49},
                               "expected": {"error": "out_of_range"}})
    return json.dumps(suite, sort_keys=True, allow_nan=False).encode()


def materialize_event(template, definition):
    """Expand trusted event inputs for every ticker in the candidate contract."""
    component = suite_for(definition)
    if component is None:
        return None
    if template.get("target") != ROLE:
        raise ValueError("equity event targets the wrong role")
    suite = json.loads(component)
    outputs = suite["test_outputs"]
    event_cases = template["cases"]
    if len(event_cases) != 4:
        raise ValueError("equity event must provide four independent reference marks")
    suite.update(id=template["id"], version=template["version"], target=ROLE,
                 contract=template["contract"], cases=[])
    for name, row in zip(outputs, event_cases):
        ticker = name.removeprefix("asset_price_")
        mark, ratio = f"starting_asset_price_{ticker}", f"equity_price_ratio_{ticker}"
        suite["test_drivers"][mark]["base"] = row["mark"]
        suite["test_drivers"][ratio]["stress"] = template["price_ratio"]
        for suffix, expected, comparison in (
                ("level", [row["mark"], row["price"]], {}),
                ("effect", [0, row["effect"]], {"baseline_drivers": [ratio]})):
            suite["cases"].append({"name": f"{ticker}_{suffix}", "field": name, **comparison,
                                   "expected": {"series": dict(zip((START, END), expected, strict=True))}})
    return suite
