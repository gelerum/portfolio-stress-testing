"""Conditional gross interest sensitivity, distinct from any portfolio value."""

from datetime import timedelta

from price_level import describe
from review_agent.issuer_contract import (
    BALANCE,
    DELTA,
    OUTPUT,
    ROLE,
    matches_definition,
)

REFERENCE_BALANCE = 1_000_000
MAX_RATE_DELTA_PP = 10
MAX_RATE_DELTA = MAX_RATE_DELTA_PP / 100


def compatible(doc, ref):
    if not isinstance(doc, dict) or doc.keys() != {"schema_version", "id", "version", "definition"}:
        return False
    return (str(doc["schema_version"]) == "1" and doc["id"] == ref.id == ROLE and doc["version"] == ref.version
            and matches_definition(doc["definition"]))


def build_entry(portfolio, start, shock, ref):
    signed = shock["magnitude"] * (1 if shock["direction"] == "up" else -1)
    day = start.isoformat()
    base = {"schema_version": "1", "fields": {
                BALANCE: {"kind": "number", "unit": "RUB", "minimum": 0, "maximum": 1e9},
                DELTA: {"kind": "number", "unit": "1", "minimum": -MAX_RATE_DELTA, "maximum": MAX_RATE_DELTA},
                OUTPUT: {"kind": "number", "unit": "RUB", "minimum": -1e8, "maximum": 1e8}},
            "observed": {}, "drivers": {BALANCE: {"default": REFERENCE_BALANCE}, DELTA: {"default": 0}},
            "initial": {}, "timeline": {"start": day, "end": day}}
    modules, missing = [], {}
    if ref is not None:
        modules.append(describe(ref))
    else:
        missing[ROLE] = {"requirements": f"Output only {OUTPUT} (RUB) as an exact binary multiply of two "
            f"current fields: {BALANCE} (RUB, range [0, 1000000000]) and {DELTA} (unit 1, range [{-MAX_RATE_DELTA},{MAX_RATE_DELTA}]). "
            "No other operation, input, contribution, conditional, fee, lag or calibration. Caller supplies all parameters.",
            "outputs": [OUTPUT]}
    return {"portfolio_snapshot_id": portfolio[0], "portfolio_sha256": portfolio[1], "base": base, "bindings": {},
            "history_start": (start - timedelta(days=7)).isoformat(), "modules": modules, "missing_modules": missing,
            "issuer_interest": {"ticker": shock["ticker"], "reference_balance_rub": REFERENCE_BALANCE,
                                "quoted_rate_delta_pp": float(signed)},
            "stress_drivers": {DELTA: {"default": float(signed / 100)}}}
