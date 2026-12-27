"""Offline conditional GPR experiments; never infer a market shock from an event.

This is a factor-only candidate contract. It does not generate a portfolio P&L,
claim a causal effect, or bypass versioned module review/approval.
"""

import hashlib
import re
from dataclasses import dataclass
from datetime import date, timedelta
from math import expm1, isfinite, log1p

SERIES_ID = "gpr.global.daily"
MIN_PAIRS = 100
MAX_AGE_DAYS = 14
MAX_ABS_DELTA_LOG1P = 5.0


class FactorUnavailable(ValueError):
    """An input or PIT factor series is not suitable for this calculation."""


@dataclass(frozen=True)
class FactorRequest:
    original_text: str
    as_of: date
    horizon_calendar_days: int
    exclusions: tuple[str, ...]
    shock_kind: str  # user_explicit | illustrative_historical_range
    delta_log1p: tuple[float, ...] = ()
    explicit_input: str = ""  # separately supplied numeric instruction, NOT inferred from original_text

    def __post_init__(self):
        if not isinstance(self.original_text, str) or not self.original_text.strip() or type(self.as_of) is not date:
            raise FactorUnavailable("original hypothesis and cutoff are required")
        if type(self.horizon_calendar_days) is not int or not 1 <= self.horizon_calendar_days <= 90:
            raise FactorUnavailable("horizon must be 1..90 calendar days")
        if not isinstance(self.exclusions, tuple) or any(
            not isinstance(term, str) or not term.strip() or term.casefold() not in self.original_text.casefold()
            for term in self.exclusions
        ):
            raise FactorUnavailable("exclusions must be verbatim fragments of the original hypothesis")
        if not isinstance(self.explicit_input, str) or not isinstance(self.delta_log1p, tuple):
            raise FactorUnavailable("factor assumptions must be immutable and structured")
        if self.shock_kind == "user_explicit":
            if not self.explicit_input.strip() or not 1 <= len(self.delta_log1p) <= 8:
                raise FactorUnavailable("explicit factor shocks require a separate numeric instruction")
        elif self.shock_kind == "illustrative_historical_range":
            if self.delta_log1p or self.explicit_input:
                raise FactorUnavailable("illustrative scale cannot contain a supplied or inferred shock")
        else:
            raise FactorUnavailable("unknown factor shock origin")
        if any(type(delta) not in (int, float) or not isfinite(delta)
               or abs(delta) > MAX_ABS_DELTA_LOG1P for delta in self.delta_log1p):
            raise FactorUnavailable("non-finite or unsupported GPR shock")


def _percentile(sorted_values, fraction):
    position = fraction * (len(sorted_values) - 1)
    lower = int(position)
    weight = position - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[min(lower + 1, len(sorted_values) - 1)] * weight


def calculate_gpr(request: FactorRequest, series: dict) -> dict:
    """Return only a labelled index sensitivity on an already-selected Market Data vintage."""
    params = series.get("params", {})
    proof = params.get("publication_evidence", {})
    if (series.get("provider") != "gpr_author_archive" or series.get("unit") != "index"
            or series.get("frequency") != "daily" or params.get("column") != "GPRD"
            or proof.get("kind") not in {"github_public_master_push", "first_retrieval"}
            or not re.fullmatch(r"[0-9a-f]{64}", params.get("sha256", ""))
            or not re.fullmatch(r"20\d{6}", params.get("release", "")) or not series.get("source_url")):
        raise FactorUnavailable("GPR source lacks a versioned, evidenced daily index")
    published = series.get("published_at")
    try:
        release_day = date.fromisoformat(f"{params['release'][:4]}-{params['release'][4:6]}-{params['release'][6:]}")
        published_day = date.fromisoformat(published)
        if not release_day < published_day <= request.as_of:
            raise FactorUnavailable("GPR vintage was not available at the cutoff")
        values = {}
        for row in series.get("observations", []):
            day = date.fromisoformat(row["date"])
            available = date.fromisoformat(row["available_at"])
            value = row["value"]
            if (day > release_day or not published_day <= available <= request.as_of
                    or day in values or type(value) not in (int, float) or not 0 <= value <= 1_000_000):
                raise FactorUnavailable("GPR observations violate point-in-time or value constraints")
            values[day] = float(value)
    except (KeyError, TypeError) as exc:
        raise FactorUnavailable("malformed GPR vintage") from exc
    if not values:
        raise FactorUnavailable("no GPR observations at the cutoff")
    baseline_day = max(values)
    if (request.as_of - baseline_day).days > MAX_AGE_DAYS:
        raise FactorUnavailable("latest GPR observation is stale")
    base = values[baseline_day]
    pairs = sorted(log1p(value) - log1p(values[day - timedelta(days=request.horizon_calendar_days)])
                   for day, value in values.items()
                   if day.toordinal() > request.horizon_calendar_days
                   and day - timedelta(days=request.horizon_calendar_days) in values)
    if request.shock_kind == "illustrative_historical_range":
        if len(pairs) < MIN_PAIRS:
            raise FactorUnavailable("not enough dated observations for an illustrative historical scale")
        deltas = (_percentile(pairs, 0.10), _percentile(pairs, 0.90))
    else:
        deltas = request.delta_log1p
    points = []
    for delta in deltas:
        level = base if delta == 0 else expm1(log1p(base) + delta)
        if not isfinite(level) or level < 0:
            raise FactorUnavailable("the conditional GPR index would be negative or non-finite")
        points.append({"delta_log1p": float(delta), "conditional_index": level,
                       "outside_observed_change_range": not pairs or delta < pairs[0] or delta > pairs[-1]})
    return {"result_type": "conditional_factor_sensitivity", "factor_id": SERIES_ID,
            "unit": "index", "original_text": request.original_text,
            "original_text_sha256": hashlib.sha256(request.original_text.encode()).hexdigest(),
            "as_of": request.as_of.isoformat(), "horizon_calendar_days": request.horizon_calendar_days,
            "exclusions": list(request.exclusions), "shock_kind": request.shock_kind,
            "explicit_input": request.explicit_input if request.shock_kind == "user_explicit" else None,
            "baseline_day": baseline_day.isoformat(), "baseline_index": base,
            "vintage_published_at": published, "vintage_release": params.get("release"),
            "source_url": series["source_url"], "source_sha256": params["sha256"],
            "publication_evidence": dict(proof), "historical_pairs_count": len(pairs),
            "historical_scale_quantiles": [0.10, 0.90] if request.shock_kind == "illustrative_historical_range" else None,
            "points": points, "missing_link": "event_to_factor_magnitude_not_estimated",
            "not_event_prediction": True, "not_portfolio_result": True}
