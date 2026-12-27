import json
import math

import pytest
from scenario_scoring import score_case


def score(want, got, **options):
    return score_case({"series": got}, {"series": want}, **options)


def test_three_metrics_use_one_reference_series():
    result = score({"day1": 100, "day2": 50}, {"day1": 102, "day2": 53})
    assert result["metrics"] == pytest.approx({"max_normalized_error_pct": 3, "mape_pct": 4,
                                              "nrmse_pct": 100 * math.sqrt(13 / 12500)})
    assert not result["passed"] and result["failed_date"] == "day2"


@pytest.mark.parametrize("scale", [1, 1000, 1e-200, 1e200])
def test_common_threshold_is_inclusive_and_independent_of_scale(scale):
    expected = {"day1": scale, "day2": -scale}
    result = score(expected, {"day1": scale * 1.01, "day2": -scale}, field="any_field")
    assert result["passed"] and result["metrics"]["max_normalized_error_pct"] == pytest.approx(1)
    assert not score(expected, {"day1": scale * 1.011, "day2": -scale})["passed"]


def test_target_zeros_and_explicit_invariants():
    want, got = {"before": 20, "closed": 0}, {"before": 20, "closed": 0.1}
    general = score(want, got)
    assert general["passed"]
    assert general["metrics"] == {"max_normalized_error_pct": 0.5, "mape_pct": None, "nrmse_pct": 0.5}
    assert score(want, got, field="transit_flow")["failed_date"] == "closed"
    assert score(want, got, exact_zero_dates=["closed"])["failed_date"] == "closed"
    with pytest.raises(ValueError, match="numeric zero points"):
        score(want, got, exact_zero_dates=["before"])
    assert not score({"day": 0}, {"day": 1e-20})["passed"]
    result = score({"day": 0}, {"day": 0})
    assert result == {"passed": True, "failed_date": None,
                      "metrics": {"max_normalized_error_pct": 0, "mape_pct": None, "nrmse_pct": None}}


def test_exact_checks_dates_types_and_error_codes():
    assert not score({"day": 100}, {"day": 100.1}, exact=True)["passed"]
    assert not score({"day": True}, {"day": 1})["passed"]
    assert not score({"day": 1}, {"day": True})["passed"]
    assert score({"day": 1}, {})["failed_date"] == "day"
    assert score_case({"error": "out_of_range"}, {"error": "out_of_range"})["passed"]
    assert not score_case({"error": "out_of_range"}, {"error": "snapshot_fields"})["passed"]


def test_unrepresentably_large_ratio_still_fails_without_emitting_nonfinite_json():
    result = score({"day": 5e-324}, {"day": 1e308})
    assert not result["passed"]
    json.dumps(result, allow_nan=False)
