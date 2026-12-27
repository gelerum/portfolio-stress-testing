"""One versioned scoring policy shared by Review RPC and the offline runner."""

import hashlib
import json
import math
from decimal import Decimal, localcontext
from pathlib import Path

_POLICY_BYTES = Path(__file__).with_name("scenarios").joinpath("scoring-policy.json").read_bytes()
SCORING_POLICY = json.loads(_POLICY_BYTES)
SCORING_SHA256 = hashlib.sha256(_POLICY_BYTES).hexdigest()
_LIMIT = SCORING_POLICY["max_normalized_error_pct"]
if SCORING_POLICY["schema_version"] != 1 or type(_LIMIT) not in (int, float) or not 0 <= _LIMIT <= 100:
    raise ValueError("invalid scenario scoring policy")
_ZERO_FIELDS = frozenset(SCORING_POLICY["exact_zero_fields"])


def _decimal(value):
    if type(value) is int or (type(value) is float and math.isfinite(value)):
        return Decimal(str(value))
    return None


def _json_number(value):
    # Scores that cannot be represented as finite JSON numbers are unavailable in the report.
    if value is not None:
        number = float(value)
        if math.isfinite(number):
            return number
    return None


def score_case(actual, expected, *, field=None, exact=False, exact_zero_dates=()):
    if "series" not in expected or "series" not in actual:
        return {"passed": actual == expected}

    want, got = expected["series"], actual["series"]
    if any(day not in want or _decimal(want[day]) != 0 for day in exact_zero_dates):
        raise ValueError("exact_zero_dates must name numeric zero points in expected.series")
    if got.keys() != want.keys():
        return {"passed": False, "failed_date": min(got.keys() ^ want.keys())}

    dates = sorted(want)
    if all(type(want[day]) is bool for day in dates):
        day = next((day for day in dates if got[day] is not want[day]), None)
        return {"passed": day is None, "failed_date": day}
    target = [_decimal(want[day]) for day in dates]
    real = [_decimal(got[day]) for day in dates]
    if not dates or any(value is None for value in target):
        raise ValueError("expected.series must contain only finite numbers or only booleans")
    metrics = {"max_normalized_error_pct": None, "mape_pct": None, "nrmse_pct": None}
    if None in real:
        return {"passed": False, "failed_date": dates[real.index(None)], "metrics": metrics}

    with localcontext() as context:
        # Wide exponent range avoids overflow/underflow when squaring binary64 values.
        context.prec = 34
        errors = [abs(a - b) for a, b in zip(real, target, strict=True)]
        worst = max(range(len(dates)), key=errors.__getitem__)
        peak = max(map(abs, target))
        max_error = 100 * errors[worst] / peak if peak else (Decimal(0) if not errors[worst] else None)
        mape = (100 * sum(e / abs(v) for e, v in zip(errors, target, strict=True)) / len(dates)
                if all(target) else None)
        nrmse = 100 * (sum(e * e for e in errors) / sum(v * v for v in target)).sqrt() if peak else None
        metrics = {"max_normalized_error_pct": _json_number(max_error),
                   "mape_pct": _json_number(mape), "nrmse_pct": _json_number(nrmse)}
        required_zeros = set(exact_zero_dates)
        if field in _ZERO_FIELDS:
            required_zeros.update(day for day, value in zip(dates, target, strict=True) if not value)
        failed = next((day for day, error in zip(dates, errors, strict=True)
                       if error and (exact or day in required_zeros)), None)
        if failed is None and (max_error is None or max_error > Decimal(str(_LIMIT))):
            failed = dates[worst]
    return {"passed": failed is None, "failed_date": failed, "metrics": metrics}
