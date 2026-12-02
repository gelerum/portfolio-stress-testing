from dataclasses import replace

import pytest
from rebalance_replay import Mark
from replay_iteration import forward_control, shared_drawdown, weekend_control


def mark(day, oil=100):
    return Mark(day, oil, 100, day)


def test_weekends_do_not_change_opening_or_terminal_dates():
    dates = (
        "2025-03-02",
        "2025-03-03",
        "2025-03-07",
        "2025-03-08",
        "2025-03-10",
        *(f"2025-03-{day:02}" for day in (11, 12, 13, 14, 17, 18, 19, 20)),
        "2025-03-22",
    )
    result = weekend_control([mark(d) for d in dates])
    assert (result["start"], result["end"]) == ("2025-03-03", "2025-03-20")
    assert result["trimmed_edge_marks"] == 2
    assert result["weekend_marks_removed"] == 1
    assert result["pass"]


def test_drawdown_compares_only_the_shared_grid():
    series = {
        "series": [
            {"date": "fri", "value_rub": 1_000_000},
            {"date": "sat", "value_rub": 1_200_000},
            {"date": "mon", "value_rub": 900_000},
        ]
    }
    assert shared_drawdown(series, {"fri", "mon"}) == pytest.approx(10)
    assert shared_drawdown(series, {"fri", "sat", "mon"}) == pytest.approx(25)
    with pytest.raises(ValueError, match="shared risk grid"):
        shared_drawdown(series, {"fri", "tue"})


def test_future_values_do_not_select_the_rule_and_late_data_is_rejected():
    prior = [mark(f"2025-01-{day:02}") for day in range(2, 12)] + [
        mark("2025-06-30", 130)
    ]
    later = [mark(f"2025-07-{day:02}") for day in range(1, 11)] + [
        mark("2025-12-30", 60)
    ]
    seq = [("prior", "2025-06-30", prior), ("later", "2025-12-31", later)]
    row = forward_control(seq)["rows"][0]
    assert row["selected"] == "hold"
    assert "hold" not in row["window_leaders"]
    seq[-1][2][-1] = replace(later[-1], oil=170)
    assert forward_control(seq)["rows"][0]["selected"] == "hold"
    prior[-1] = replace(prior[-1], known_date="2025-07-01")
    with pytest.raises(ValueError, match="available before evaluation"):
        forward_control(seq)
