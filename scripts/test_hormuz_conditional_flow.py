import pytest
from hormuz_conditional_flow import (
    AFFECTED,
    CANCELLED,
    FLOW,
    evaluate,
    evaluate_text,
    volume_scope,
)
from tanker_flow_intake import (
    HORMUZ_INSURANCE,
    PARAMETER_EXAMPLE,
    TankerParametersRequired,
)

ASSUMPTIONS = {"assumption_basis": "explicit_hypothetical", "assumption_note": "Synthetic test inputs, not observations",
               "start": "2026-01-01", "scope": volume_scope(), FLOW: 12, AFFECTED: 0.5, CANCELLED: 0.25}


def test_exact_module_runs_monthly_conditional_pilot_without_closure_or_pnl():
    report = evaluate(ASSUMPTIONS)
    assert report["end_exclusive"] == "2026-02-01"
    assert report["daily"][0]["retained_million_bbl_per_day"] == 10.5
    assert len(report["daily"]) == 31
    assert report["conditional_tanker_loss_million_bbl"] == 46.5
    assert report["route_closed"] is report["portfolio_effect_modelled"] is False
    assert "пролив открыт" in report["original_text"]
    assert "Другие суда продолжают" in report["original_text"]


def test_zero_loss_with_full_replacement_and_leap_month():
    report = evaluate({**ASSUMPTIONS, "start": "2028-02-01", CANCELLED: 0})
    assert report["end_exclusive"] == "2028-03-01"
    assert len(report["daily"]) == 29
    assert report["conditional_tanker_loss_million_bbl"] == 0


def test_calendar_month_end_does_not_silently_truncate():
    with pytest.raises(ValueError, match="first day of a calendar month"):
        evaluate({**ASSUMPTIONS, "start": "2026-01-31"})


@pytest.mark.parametrize("scope_override", [
    {"route": "panama"}, {"period": "previous_month"}, {"cargo": "all_cargo"},
    {"cancelled_share_denominator": "baseline_tanker_volume"}, {"affected_share_denominator": "ship_count"},
])
def test_inconsistent_scope_or_denominator_is_rejected(scope_override):
    with pytest.raises(ValueError, match="same Hormuz tanker cargo and period"):
        evaluate({**ASSUMPTIONS, "scope": {**volume_scope(), **scope_override}})


def test_intact_hypothesis_with_typed_line_follows_same_conditional_contract():
    text = HORMUZ_INSURANCE + "\n" + PARAMETER_EXAMPLE
    report = evaluate_text(text)
    assert report["original_text"] == HORMUZ_INSURANCE
    assert report["submitted_description"] == text
    assert report["conditional_tanker_loss_million_bbl"] == 46.5
    assert report["start_inclusive"] == "2027-01-01"
    assert not report["portfolio_effect_modelled"]


@pytest.mark.parametrize("line", ["", PARAMETER_EXAMPLE.replace("затронутого объёма", "всего объёма"),
                                  PARAMETER_EXAMPLE.replace("50%", "150%"), PARAMETER_EXAMPLE + "\nПролив закрыт."])
def test_text_does_not_infer_or_borrow_tanker_parameters(line):
    with pytest.raises(TankerParametersRequired):
        evaluate_text((HORMUZ_INSURANCE + "\n" + line).strip())


def test_closed_strait_is_not_routed_to_open_strait_pilot():
    with pytest.raises(ValueError, match="requires the unmodified open-strait hypothesis"):
        evaluate_text(HORMUZ_INSURANCE.replace("пролив открыт", "пролив закрыт") + "\n" + PARAMETER_EXAMPLE)


def test_modified_module_is_not_executed(tmp_path, monkeypatch):
    replacement = tmp_path / "different.yaml"
    replacement.write_text("not the pinned module", encoding="utf-8")
    monkeypatch.setattr("hormuz_conditional_flow.MODULE_PATH", replacement)
    with pytest.raises(ValueError, match="module bytes changed"):
        evaluate(ASSUMPTIONS)


@pytest.mark.parametrize("updates", [
    {"assumption_basis": "inferred_from_news"}, {"assumption_note": ""},
    {FLOW: -1}, {AFFECTED: 1.01}, {CANCELLED: True}, {CANCELLED: float("nan")},
])
def test_invalid_or_inferred_input_is_not_run(updates):
    with pytest.raises(ValueError):
        evaluate({**ASSUMPTIONS, **updates})
