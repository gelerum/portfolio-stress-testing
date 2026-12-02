import pytest
from score_report_pilot import ORDERS, summarize


def balanced_attempts():
    return [
        {"participant": f"P{n:02}", "case": case, "format": fmt, "position": str(i),
         "seconds": "70" if fmt == "graph" else "100", "timeout": "0", "a": "1", "b": "1", "c": "1", "d": "1"}
        for n, order in enumerate(list(ORDERS) * 2, 1) for i, (case, fmt) in enumerate(order, 1)
    ]


def test_paired_criterion_and_descriptive_strata():
    summary = summarize(balanced_attempts())
    assert summary["participants"] == 8
    assert set(summary["order_counts"].values()) == {2}
    assert summary["median_ratio"] == 0.7
    assert summary["pilot_criterion_met"] is True
    assert summary["by_case_and_format"]["B-table"]["all_correct"] == 4


def test_speed_is_not_enough_when_accuracy_drops():
    attempts = balanced_attempts()
    attempts[0].update(timeout="1", seconds="240")
    attempts[3]["d"] = "0"
    summary = summarize(attempts)
    assert summary["median_ratio"] == 0.7
    assert summary["pilot_criterion_met"] is False
    assert summary["by_format"]["graph"]["timeouts"] == 1
    assert summary["by_format"]["graph"]["interpretation_errors_non_timeout"] == 1


def test_absent_correct_attempts_leaves_timing_criterion_unmeasured():
    attempts = balanced_attempts()
    for row in attempts:
        if row["format"] == "table":
            row["a"] = "0"
    assert summarize(attempts)["pilot_criterion_met"] is None


@pytest.mark.parametrize("update", [{"seconds": "nan"}, {"participant": "name"}, {"position": "2"}])
def test_rejects_invalid_attempts(update):
    attempts = balanced_attempts()
    attempts[0].update(update)
    with pytest.raises(ValueError):
        summarize(attempts)