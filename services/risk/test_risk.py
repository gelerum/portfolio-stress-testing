import pytest

from calculate_risk import calculate_risk, calculate_var


def test_max_loss_and_quantile():
    assert calculate_risk(100, [100, 95, 98]) == 0.05
    assert calculate_var([0.1, 0.2, 0.3], 0.5) == 0.2


def test_overflow_is_rejected():
    with pytest.raises(ValueError, match="конечным"):
        calculate_risk(1e308, [-1e308])
