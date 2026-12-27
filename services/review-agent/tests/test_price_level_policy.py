import json

import interest_policy
from price_level_policy import ROLE, suite_for
from scenario_runner import run_suite_bytes


def product(ticker, ratio_ticker=None):
    return {"op": "multiply", "args": [{"op": "current", "name": f"starting_asset_price_{ticker}"},
                                        {"op": "current", "name": f"equity_price_ratio_{ratio_ticker or ticker}"}]}


def test_independent_tests_cover_a_new_combination_not_a_ticker_recipe():
    definition = {"outputs": {f"asset_price_{ticker}": product(ticker) for ticker in ("YDEX", "LKOH")}}
    raw_suite = suite_for(definition)
    raw = json.dumps({"schema_version": "1", "id": ROLE, "version": 2, "definition": definition}).encode()
    result = run_suite_bytes(raw, raw_suite)
    assert result["passed"] and len(result["cases"]) == 8
    definition["outputs"]["asset_price_YDEX"] = product("YDEX", "LKOH")
    assert suite_for(definition) is None
    definition["outputs"]["asset_price_YDEX"] = {"op": "literal", "value": 320, "unit": "RUB/share"}
    assert suite_for(definition) is None


def test_issuer_interest_policy_checks_bounds_and_scales_inputs():
    expr = {"op": "multiply", "args": [{"op": "current", "name": name} for name in (
        "reference_balance_rub", "lending_rate_change_ratio")]}
    definition = {"parameters": {}, "outputs": {"annual_gross_interest_change_rub": expr}}
    suite = interest_policy.suite_for(definition)
    raw = json.dumps({"schema_version": "1", "id": interest_policy.ROLE, "version": 2, "definition": definition}).encode()
    result = run_suite_bytes(raw, suite)
    assert result["passed"] and len(result["cases"]) == 5
    definition["parameters"] = {"unexpected": {"value": 0.01, "unit": "1"}}
    assert interest_policy.suite_for(definition) is None
    definition["parameters"] = {}
    expr["args"][1] = {"op": "literal", "value": -.01, "unit": "1"}
    assert interest_policy.suite_for(definition) is None
