"""Independent policy for annualized lending-rate sensitivity (v1)."""

import json

from regional_fixture import END, START
from review_agent.issuer_contract import (
    BALANCE,
    DELTA,
    OUTPUT,
    ROLE,
    matches_definition,
)


def suite_for(definition):
    if not matches_definition(definition):
        return None
    rate, balance, metric = DELTA, BALANCE, OUTPUT
    suite = {"id": ROLE, "version": 1, "fixture": "regional_asof_v1",
             "contract": "Change in annualized gross interest on a hypothetical fixed RUB balance. "
                         "Multiply the balance by the signed change in the annual lending rate in unit 1. "
                         "Do not project portfolio or issuer market value, loan volumes, fees, or funding costs.",
             "test_observations": {}, "test_drivers": {
                 balance: {"field": {"unit": "RUB", "minimum": 0, "maximum": 1e9}, "base": 1_000_000},
                 rate: {"field": {"unit": "1", "minimum": -0.1, "maximum": 0.1}, "base": 0, "stress": -0.01}},
             "test_outputs": {metric: {"unit": "RUB", "minimum": -1e8, "maximum": 1e8}}, "cases": []}
    for name, changes, initial, later in (
            ("neutral_then_one_pp_cut", {}, 0, -10000),
            ("increase_with_larger_exposure", {balance: 2_500_000, rate: .032}, 80000, -25000),
            ("zero_exposure_no_effect", {balance: 0, rate: -.1}, 0, 0),
            ("quarter_pass_through", {rate: -.0025}, -2500, -10000)):
        suite["cases"].append({"name": name, "field": metric, "driver_values": changes,
                               "expected": {"series": {START: initial, END: later}}})
    suite["cases"].append({"name": "reject_change_outside_review_bounds", "driver_values": {rate: .11},
                           "expected": {"error": "out_of_range"}})
    return json.dumps(suite, sort_keys=True, allow_nan=False).encode()
