import pytest
from rebalance_replay import Mark, replay
from weekend_cost_stress import run_window


def test_weekend_execution_cost_uses_prior_price_and_reconciles_cash():
    marks = [
        Mark("2025-03-07", 100, 100, "2025-03-07"),
        Mark("2025-03-08", 140, 95, "2025-03-08"),
    ]
    options = {"execution": "fixed-quantity"}
    base = replay(marks, "drift-band", 10, **options)
    same = replay(
        marks, "drift-band", 10, execution_costs_bp={"2025-03-08": 10}, **options
    )
    assert base == same
    # Force drift above the band on a prior eligible close, then fill on Saturday.
    marks.insert(1, Mark("2025-03-07", 140, 100, "2025-03-07"))
    marks[0] = Mark("2025-03-06", 100, 100, "2025-03-06")
    schedule = {"2025-03-08": 100}
    result = replay(marks, "drift-band", 10, execution_costs_bp=schedule, **options)[
        "series"
    ][-1]
    other = replay(
        [*marks[:-1], Mark("2025-03-08", 120, 110, "2025-03-08")],
        "drift-band",
        10,
        execution_costs_bp=schedule,
        **options,
    )["series"][-1]
    assert result["order_quantity"] == other["order_quantity"]
    assert result["turnover_rub"] > 0
    assert result["fee_rub"] == pytest.approx(result["turnover_rub"] * 0.01)
    assert result["value_before_trade_rub"] - result["fee_rub"] == pytest.approx(
        result["value_rub"]
    )
    assert result["cash_rub"] >= 0


def test_no_weekend_marks_is_exact_negative_control():
    dates = ("03", "04", "05", "06", "07", "10", "11", "12", "13", "14", "17")
    result = run_window(
        [
            Mark(f"2025-03-{d}", 100 + i * 10, 100, f"2025-03-{d}")
            for i, d in enumerate(dates)
        ]
    )
    assert result["weekend_marks"] == 0
    assert all(
        c["same_leaders"]
        and all(not any(s["delta"].values()) for s in c["strategies"].values())
        for c in result["cases"]
    )


def test_all_execution_rate_reaches_weekday_trades_but_not_hold():
    dates = ("03", "04", "05", "06", "07", "10", "11", "12", "13", "14", "17")
    marks = [Mark(f"2025-03-{d}", 100, 100, f"2025-03-{d}") for d in dates]
    result = run_window(marks, all_executions=True)
    base, stress = result["cases"][0], result["cases"][-1]
    assert base["strategies"] == run_window(marks)["cases"][0]["strategies"]
    assert stress["rate_bp"] == 100
    for strategy in ("upfront", "staggered"):
        row = stress["strategies"][strategy]
        assert row["turnover_rub"] > 0 and row["weekend_turnover_rub"] == 0
        assert row["fees_rub"] == pytest.approx(row["turnover_rub"] / 100)
        assert row["delta"]["fees_rub"] > 0
    assert not any(stress["strategies"]["hold"]["delta"].values())


def test_opening_weekend_fee_and_invalid_schedule():
    marks = [Mark("2025-03-08", 100, 100, "2025-03-08")]
    row = replay(
        marks,
        "upfront",
        10,
        execution="fixed-quantity",
        execution_costs_bp={"2025-03-08": 100},
    )["series"][0]
    assert row["fee_rub"] == pytest.approx(0.01 * row["turnover_rub"])
    assert row["fee_rub"] > 0
    for schedule in ({"2025-03-09": 10}, {"2025-03-08": 101}):
        with pytest.raises(ValueError, match="execution fees"):
            replay(marks, "hold", 10, execution_costs_bp=schedule)
