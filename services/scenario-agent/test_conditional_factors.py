from datetime import date, timedelta
from math import isfinite

import pytest
from conditional_factors import FactorRequest, FactorUnavailable, calculate_gpr

SCENARIO = ("Ормузский пролив открыт, но крупные страховщики на месяц перестают покрывать проход танкеров. "
            "Другие суда продолжают ходить по прежнему расписанию.")


def _series():
    start = date(2026, 5, 21)
    rows = [[(start + timedelta(days=index)).isoformat(), float(50 + (index % 2) * 10), "2026-11-17"]
            for index in range(180)]
    return {"provider": "gpr_author_archive", "unit": "index", "frequency": "daily",
            "source_url": "https://raw.githubusercontent.com/iacoviel/iacoviel.github.io/commit/file.xls",
            "published_at": "2026-11-17", "params": {"column": "GPRD", "sha256": "a" * 64,
            "release": "20261116", "publication_evidence": {"kind": "github_public_master_push", "event_id": "123"}},
            "observations": [{"date": day, "value": value, "available_at": available}
                             for day, value, available in rows]}


def _request(**updates):
    values = {"original_text": SCENARIO, "as_of": date(2026, 11, 28), "horizon_calendar_days": 1,
              "exclusions": ("Ормузский пролив открыт", "Другие суда продолжают ходить"),
              "shock_kind": "illustrative_historical_range"}
    values.update(updates)
    return FactorRequest(**values)


def test_illustrative_scale_preserves_terms_and_never_poses_as_pnl_or_event_prediction():
    result = calculate_gpr(_request(), _series())
    assert result["result_type"] == "conditional_factor_sensitivity"
    assert result["not_portfolio_result"] is True and result["not_event_prediction"] is True
    assert "portfolio_rub" not in result and result["missing_link"] == "event_to_factor_magnitude_not_estimated"
    assert result["historical_pairs_count"] == 179
    assert len(result["points"]) == 2
    assert result["points"][0]["delta_log1p"] < 0 < result["points"][1]["delta_log1p"]
    assert result["exclusions"] == list(_request().exclusions)
    assert result["vintage_published_at"] == "2026-11-17"
    assert all(isfinite(point["conditional_index"]) for point in result["points"])


def test_explicit_zero_is_identity_and_requires_separate_user_instruction():
    request = _request(shock_kind="user_explicit", delta_log1p=(0, 0.1),
                       explicit_input="Отдельная настройка: Δlog(1+GPR)=0 или +0.1")
    result = calculate_gpr(request, _series())
    assert result["points"][0]["conditional_index"] == result["baseline_index"]
    assert result["shock_kind"] == "user_explicit"
    with pytest.raises(FactorUnavailable, match="separate numeric instruction"):
        _request(shock_kind="user_explicit", delta_log1p=(0.1,))
    with pytest.raises(FactorUnavailable, match="illustrative scale"):
        _request(delta_log1p=(0.1,))


@pytest.mark.parametrize("updates", [
    {"exclusions": ("пролив закрыт",)},
    {"horizon_calendar_days": 0},
    {"horizon_calendar_days": 91},
    {"shock_kind": "user_explicit", "delta_log1p": (float("nan"),), "explicit_input": "test"},
    {"shock_kind": "user_explicit", "delta_log1p": (6.0,), "explicit_input": "test"},
])
def test_invalid_plan_does_not_run(updates):
    with pytest.raises(FactorUnavailable):
        _request(**updates)


def test_publication_cutoff_staleness_and_future_rows_fail_closed():
    with pytest.raises(FactorUnavailable, match="not available"):
        calculate_gpr(_request(as_of=date(2026, 11, 16)), _series())
    with pytest.raises(FactorUnavailable, match="stale"):
        calculate_gpr(_request(as_of=date(2026, 12, 20)), _series())
    bad = _series()
    bad["observations"][0]["available_at"] = "2026-11-29"
    with pytest.raises(FactorUnavailable, match="point-in-time"):
        calculate_gpr(_request(), bad)
    bad = _series()
    bad["params"]["publication_evidence"] = {}
    with pytest.raises(FactorUnavailable, match="evidenced"):
        calculate_gpr(_request(), bad)
    bad = _series()
    bad["observations"][-1]["date"] = "2026-11-18"
    with pytest.raises(FactorUnavailable, match="point-in-time"):
        calculate_gpr(_request(), bad)


def test_calendar_gaps_are_not_interpolated():
    series = _series()
    series["observations"] = series["observations"][:99] + series["observations"][100:]
    result = calculate_gpr(_request(), series)
    assert result["historical_pairs_count"] == 177
    with pytest.raises(FactorUnavailable, match="not enough dated observations"):
        calculate_gpr(_request(), {**series, "observations": series["observations"][-50:]})
