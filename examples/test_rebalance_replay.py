from datetime import date

import pytest
from rebalance_replay import (
    INITIAL,
    START_RUB,
    STRATEGIES,
    TARGET,
    Mark,
    fill_order,
    fixed_order,
    rebalance,
    replay,
)


def flat_marks(start_month=1):
    return [Mark(d, 100, 100, d) for d in (date(2024, start_month, i).isoformat() for i in range(1, 13))]


@pytest.mark.parametrize("oil,fund,target", [(80, 20, 0.6), (50, 50, 0.6), (60, 40, 0.6)])
def test_trade_is_self_financing_at_net_target(oil, fund, target):
    new_oil, new_fund, turnover, fee = rebalance(oil, fund, target, 0.003)
    net = new_oil + new_fund
    assert turnover == pytest.approx(abs(oil - new_oil) + abs(fund - new_fund))
    assert net + fee == pytest.approx(oil + fund)
    assert fee == pytest.approx(turnover * 0.003)
    assert new_oil / net == pytest.approx(target)


def test_flat_prices_have_no_profit_and_trade_count_matches_the_rule():
    marks = flat_marks() + flat_marks(2)
    rows = {name: replay(marks, name, 10) for name in STRATEGIES}
    for result in rows.values():
        assert result["end_rub"] == pytest.approx(START_RUB - result["fees_rub"])
        assert result["max_drawdown_pct"] == pytest.approx(result["fees_rub"] / START_RUB * 100)
    assert rows["hold"]["rebalance_count"] == 0
    assert rows["hold"]["series"][-1]["oil_weight"] == pytest.approx(INITIAL)
    assert rows["staggered"]["rebalance_count"] == 3
    assert [r["date"] for r in rows["staggered"]["series"] if r["target_oil_weight"] is not None] == [
        "2024-01-01", "2024-01-06", "2024-01-11"]
    assert rows["staggered"]["series"][-1]["oil_weight"] == pytest.approx(TARGET)
    assert [r["date"] for r in rows["monthly"]["series"] if r["target_oil_weight"] is not None] == [
        "2024-01-01", "2024-02-01"]


def test_band_uses_previous_available_close_not_todays_price():
    marks = [Mark("2024-01-01", 100, 100, "2024-01-01"),
             Mark("2024-01-02", 150, 100, "2024-01-02"),
             Mark("2024-01-03", 100, 100, "2024-01-03")]
    result = replay(marks, "drift-band", 0)
    assert result["series"][1]["target_oil_weight"] is None
    assert result["series"][2]["signal_date"] == "2024-01-02"
    # The triggered order executes after prices revert, not at the earlier 150 close.
    assert result["series"][2]["turnover_rub"] == pytest.approx(0)
    assert result["end_rub"] == pytest.approx(START_RUB)
    delayed = [marks[0], Mark("2024-01-02", 150, 100, "2024-01-03"), marks[2]]
    result = replay(delayed, "drift-band", 0)
    assert result["series"][2]["target_oil_weight"] is None
    assert result["unavailable_drift_signals"] == 1


def test_fixed_quantity_signal_does_not_read_fill_prices_and_partials_self_finance():
    start = flat_marks()
    down = [*start[:5], Mark(start[5].day, 80, 120, start[5].day), *start[6:]]
    up = [*start[:5], Mark(start[5].day, 120, 80, start[5].day), *start[6:]]
    bad = replay(down, "staggered", 10, execution="fixed-quantity")["series"][5]
    good = replay(up, "staggered", 10, execution="fixed-quantity")["series"][5]
    assert bad["order_quantity"] == good["order_quantity"]
    assert bad["signal_date"] == start[4].day
    assert bad["partial_fill"] and bad["cash_rub"] == pytest.approx(0)
    assert not good["partial_fill"] and good["cash_rub"] > 0
    for fill in (bad, good):
        assert fill["value_rub"] + fill["fee_rub"] == pytest.approx(fill["value_before_trade_rub"])


def test_cash_left_over_at_fill_can_be_invested_without_shorting():
    order = fixed_order((45, 50), 5, (10, 10), 0.6, 0.003)
    quantities, cash, turnover, fee, partial = fill_order(order, (4.5, 5), 5, (10, 10), 0.003)
    assert cash == pytest.approx(0, abs=1e-10)
    assert not partial and all(q >= 0 for q in quantities)
    assert 10 * sum(quantities) + fee == pytest.approx(100)
    assert fee == pytest.approx(turnover * 0.003)


def test_invalid_prices_order_and_staged_horizon_are_rejected():
    marks = flat_marks()
    for bad in ([Mark("2024-01-01", float("nan"), 100, "2024-01-01")], marks[::-1],
                [Mark("2024-01-01", 100, 100, "2023-12-31")]):
        with pytest.raises(ValueError, match="positive marks"):
            replay(bad, "hold", 0)
    with pytest.raises(ValueError, match="not enough"):
        replay(marks[:3], "staggered", 0)
    with pytest.raises(ValueError, match="fee"):
        replay(marks, "hold", -1)
