"""Shared structural boundary for the reviewed lending-rate module role."""

ROLE = "lending_rate_sensitivity"
OUTPUT = "annual_gross_interest_change_rub"
BALANCE = "reference_balance_rub"
DELTA = "lending_rate_change_ratio"


def matches_definition(definition):
    empty = {"inputs", "contributions", "parameters"}
    if (not isinstance(definition, dict) or not definition.keys() <= empty | {"outputs"}
            or any(definition.get(key, {}) != {} for key in empty)):
        return False
    operands = [{"op": "current", "name": name} for name in (BALANCE, DELTA)]
    return definition.get("outputs") in ({OUTPUT: {"op": "multiply", "args": operands}},
                                         {OUTPUT: {"op": "multiply", "args": operands[::-1]}})
