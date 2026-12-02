import pytest
from defense_replay_controls import dividend_control, fixed_delay
from rebalance_replay import Mark


def test_dividend_is_a_receivable_not_a_trade():
    dates = [f"2025-05-{day:02}" for day in range(1, 12)] + ["2025-06-02", "2025-06-03"]
    marks = [Mark(day, 100 if day < "2025-06-03" else 90, 100, day) for day in dates]
    result = dividend_control(marks, per_share=10)
    hold = result["strategies"]["hold"]
    assert hold["shares"] == 8_000
    assert hold["gross_entitlement_rub"] == 80_000
    assert hold["with_entitlement_end_rub"] == pytest.approx(1_000_000)
    assert hold["with_entitlement_max_drawdown_pct"] == pytest.approx(0)
    for row in dividend_control(marks, per_share=0)["strategies"].values():
        assert row["price_only_end_rub"] == row["with_entitlement_end_rub"]
        assert (
            row["price_only_max_drawdown_pct"]
            == row["with_entitlement_max_drawdown_pct"]
        )


def test_delay_changes_fill_not_order_size():
    same = fixed_delay([100, 100], [90, 120], [90, 120], [110, 110])
    changed = fixed_delay([100, 100], [90, 120], [110, 90], [110, 110])
    assert same["delta_end_rub"] == 0
    assert changed["order_quantity"] == same["order_quantity"]
    assert changed["on_close"] == same["on_close"]
    assert changed["delta_end_rub"] != 0
    assert changed["on_close"]["partial_fill"]
