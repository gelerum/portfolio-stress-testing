import hashlib

import pytest

from t_simulation_service.result_delivery import (
    assemble_report,
    compare_branches,
    compare_issuer_interest,
    pb,
    validate_issuer_drivers,
)


@pytest.fixture
def inputs():
    context = pb.ReportContext(run_id="f4f01c3b-c06c-4308-a73f-fc85fcadd18f", scenario_id="example",
                               title="Example", portfolio_snapshot_id="holdings-1", source="fixture",
                               assumptions=["Fixed quantities"])
    branches = []
    for digest, amount in (("a", 100), ("b", 90)):
        branch = pb.Branch(modules=[{"id": "portfolio", "version": 3, "sha256": b"x" * 32}])
        branch.result.run_id = context.run_id
        branch.result.specification_sha256 = digest * 64
        branch.result.snapshot_sha256 = "c" * 64
        for date, value in (("2026-03-02", amount), ("2026-03-01", 0)):
            branch.result.days.add(day=date).values["portfolio_rub"].number = value
        branches.append(branch)
    risk = pb.RiskInput(base_specification_sha256="a" * 64, stress_specification_sha256="b" * 64,
                        snapshot_sha256="c" * 64, worst_date="2026-03-02", contribution_date="2026-03-02",
                        positions=[{"ticker": "T", "delta_rub": -10}],
                        coverage={"total_positions": 2, "modeled_positions": 1, "comparison_dates": 2},
                        limitations=["Partial coverage"])
    risk.effects.add(date="2026-03-02", delta_rub=-10, delta_pct=-10)
    risk.effects.add(date="2026-03-01", delta_rub=0)
    return context, *branches, risk


def test_joins_dates_preserves_provenance_and_optional_percentage(inputs):
    context, base, stress, risk = inputs
    result = assemble_report(*inputs)
    assert result.context == context and result.base == base and result.stress == stress
    report = result.report
    assert [p.date for p in report.series] == ["2026-03-01", "2026-03-02"]
    assert not report.series[0].HasField("delta_pct")
    assert report.worst == report.series[1]
    assert report.coverage == risk.coverage and list(report.positions) == list(risk.positions)
    assert list(report.limitations) == ["Fixed quantities", "Partial coverage"]


def test_report_preserves_exact_recommendation_and_rejects_mismatched_pin(inputs):
    context = inputs[0]
    payload = b'{"event_context":"test","outcomes":[]}'
    context.selected_recommendation_json = payload
    context.portfolio_sha256 = bytes(range(32))
    context.scenario_id = "rec-" + hashlib.sha256(context.portfolio_sha256 + payload).hexdigest()
    saved = pb.RunReport.FromString(assemble_report(*inputs).SerializeToString())
    assert saved.context.selected_recommendation_json == payload
    assert "selected_recommendation_json" not in saved.report.DESCRIPTOR.fields_by_name
    for invalid in (b"", payload + b" "):
        context.selected_recommendation_json = invalid
        with pytest.raises(ValueError, match="selected recommendation"):
            assemble_report(*inputs)


def test_compare_branches_calculates_effects_and_evaluates_contributions(inputs):
    context, base, stress, _ = inputs
    for branch in (base, stress):
        branch.result.days[0].values["position_value_T"].number = branch.result.days[0].values["portfolio_rub"].number
    report = compare_branches(context, base, stress, ("T",)).report
    assert report.worst.date == "2026-03-02" and report.worst.delta_pct == -10
    assert report.positions[0].delta_rub == -10 and report.coverage.total_positions == 1
    assert report.coverage.end_base_value_share == 1
    partial = compare_branches(context, base, stress, ("T",), unmodeled_positions=1).report
    assert partial.coverage.modeled_positions == 1 and partial.coverage.total_positions == 2
    assert partial.worst == report.worst and partial.positions == report.positions
    assert not partial.coverage.HasField('end_base_value_share')
    # Deltas still reconcile, but the end-date position valuation does not.
    for branch in (base, stress):
        branch.result.days[0].values['position_value_T'].number -= 20
    unreconciled = compare_branches(context, base, stress, ('T',)).report
    assert not unreconciled.coverage.HasField('end_base_value_share')
    stress.modules[0].version += 1
    with pytest.raises(ValueError, match="same module versions"):
        compare_branches(context, base, stress, ("T",))


def test_issuer_sensitivity_is_not_a_valuation(inputs):
    context, base, stress, _ = inputs
    scope = context.issuer_interest
    scope.ticker = "SBER"
    scope.reference_balance_rub = 1_000_000
    scope.quoted_rate_delta_pp = -1
    for branch, value in ((base, 0), (stress, -10_000)):
        branch.modules[0].id = "lending_rate_sensitivity"
        del branch.result.days[:]
        branch.result.days.add(day="2026-03-02").values["annual_gross_interest_change_rub"].number = value
    report = compare_issuer_interest(context, base, stress, 13).report
    assert report.issuer_interest == scope
    assert report.series[0].delta_rub == -10_000 and not report.series[0].HasField("delta_pct")
    assert report.coverage.total_positions == 13 and report.coverage.modeled_positions == 0 and not report.positions
    with pytest.raises(ValueError, match="portfolio comparison"):
        compare_branches(context, base, stress, ("SBER",))
    scope.quoted_rate_delta_pp = -0.5
    with pytest.raises(ValueError, match="fixed exposure"):
        compare_issuer_interest(context, base, stress, 13)


def test_issuer_driver_validation_rejects_equivalent_product_from_different_inputs(inputs):
    scope = inputs[0].issuer_interest
    scope.reference_balance_rub = 1_000_000
    scope.quoted_rate_delta_pp = -1

    def scenario(balance, rate):
        return {"drivers": {"reference_balance_rub": {"default": balance},
                            "lending_rate_change_ratio": {"default": rate}}}

    neutral = scenario(1_000_000, 0)
    validate_issuer_drivers(scope, neutral, scenario(1_000_000, -.01))
    for base, stress in ((neutral, scenario(2_000_000, -.005)),
                         (scenario(2_000_000, 0), scenario(1_000_000, -.01)),
                         (scenario(1_000_000, False), scenario(1_000_000, -.01))):
        with pytest.raises(ValueError, match="does not match reported scope"):
            validate_issuer_drivers(scope, base, stress)
    scheduled = scenario(1_000_000, -.01)
    scheduled["drivers"]["lending_rate_change_ratio"]["periods"] = [{"value": -.02}]
    with pytest.raises(ValueError, match="does not match reported scope"):
        validate_issuer_drivers(scope, neutral, scheduled)


def test_no_underperformance_has_no_worst(inputs):
    _, _, stress, risk = inputs
    stress.result.days[0].values["portfolio_rub"].number = 110
    risk.effects[0].delta_rub = risk.effects[0].delta_pct = risk.positions[0].delta_rub = 10
    risk.ClearField("worst_date")
    assert not assemble_report(*inputs).report.HasField("worst")


@pytest.mark.parametrize(("problem", "error"), [
    ("snapshot", "same data snapshot"), ("wrong_risk", "branch specifications"),
    ("absent_date", "dates must match"), ("duplicate_date", "duplicate trajectory date"),
    ("duplicate_effect", "dates must match"), ("missing_value", "portfolio_rub"),
    ("boolean", "portfolio_rub"), ("nonfinite", "portfolio_rub"), ("wrong_delta", "risk delta"),
    ("wrong_percent", "risk percentage"), ("unexpected_percent", "percentage presence"),
    ("missing_worst", "worst date"), ("wrong_worst", "worst date"), ("coverage", "coverage"),
    ("positions_date", "contribution date"), ("duplicate_position", "position contribution"),
])
def test_rejects_mismatched_comparison(inputs, problem, error):
    _, base, stress, risk = inputs
    if problem == "snapshot":
        stress.result.snapshot_sha256 = "d" * 64
    elif problem == "wrong_risk":
        risk.base_specification_sha256 = "b" * 64
    elif problem == "absent_date":
        del stress.result.days[0]
    elif problem == "duplicate_date":
        stress.result.days[1].day = stress.result.days[0].day
    elif problem == "duplicate_effect":
        risk.effects.append(risk.effects[0])
    elif problem == "missing_value":
        del base.result.days[0].values["portfolio_rub"]
    elif problem == "boolean":
        base.result.days[0].values["portfolio_rub"].boolean = False
    elif problem == "nonfinite":
        base.result.days[0].values["portfolio_rub"].number = float("nan")
    elif problem == "wrong_delta":
        risk.effects[0].delta_rub = -11
    elif problem == "wrong_percent":
        risk.effects[0].delta_pct = -0.1
    elif problem == "unexpected_percent":
        risk.effects[1].delta_pct = 0
    elif problem == "missing_worst":
        risk.ClearField("worst_date")
    elif problem == "wrong_worst":
        risk.worst_date = "2026-03-01"
    elif problem == "coverage":
        risk.coverage.comparison_dates = 1
    elif problem == "positions_date":
        risk.contribution_date = "2026-03-03"
    elif problem == "duplicate_position":
        risk.positions.append(risk.positions[0])
    with pytest.raises(ValueError, match=error):
        assemble_report(*inputs)
