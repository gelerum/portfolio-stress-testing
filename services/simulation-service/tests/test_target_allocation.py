import json
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from t_simulation_service.decision import _target_decision, historical_var
from t_simulation_service.target_allocation import TargetProfile, Weight, allocate


def profile():
    return TargetProfile('demo', 1, 'p', b'a' * 32, '2026-11-27', 100, 1000, 0,
                         (Weight('A', 4000, 1), Weight('B', 2500, 1), Weight('C', 2500, 1)), 'ab' * 32)


def test_multiple_legs_and_cash_are_self_financing():
    q, cash, fees, start = allocate(profile(), {'A': 10, 'B': 0, 'C': 0}, {'A': 10, 'B': 10, 'C': 10})
    assert (q, cash, fees, start) == ({'A': 4, 'B': 2, 'C': 2}, 19, 1, 100)


def test_same_profile_does_not_optimize_the_trade_using_the_shock():
    q = {'A': Decimal(10), 'B': Decimal(0), 'C': Decimal(0)}
    marks = dict.fromkeys(q, Decimal(10))
    base, stress = [(10, 10, 10)], [(5, 12, 12)]
    one = _target_decision(profile(), q, marks, ['2026-11-30'], [base, stress])
    two = _target_decision(profile(), q, marks, ['2026-11-30'], [base, [(1, 50, 100)]])
    assert one.target_allocation.execution_sha256 == two.target_allocation.execution_sha256
    assert one.execution == two.execution and one.base == two.base and one.stress != two.stress
    assert (one.base.series[0].hold_rub, one.base.series[0].rebalance_rub) == (100, 99)
    assert (one.stress.series[0].hold_rub, one.stress.series[0].rebalance_rub) == (50, 87)
    assert Fraction(str(one.execution.fees_rub)) == 1
    with pytest.raises(ValueError):
        allocate(profile(), q, {**marks, 'D': Decimal(10)})


def test_five_session_var_requires_common_verified_history():
    p = profile()
    q = {'A': Decimal(10), 'B': Decimal(0), 'C': Decimal(0)}
    marks = dict.fromkeys(q, Decimal(10))
    decision = _target_decision(p, q, marks, ['2026-11-30'], [[(10, 10, 10)], [(5, 12, 12)]])
    assert tuple(decision.stress.series[0].asset_prices_rub) == (5, 12, 12)
    anchor = date.fromisoformat(p.mark_date)
    dates = [anchor - timedelta(days=i) for i in range(110, -1, -1) if (anchor - timedelta(days=i)).weekday() < 5]
    series = {t: {'dataset': f'moex.close.{t}', 'unit': 'RUB/share', 'rows': [
        {'day': d.isoformat(), 'available_at': (d + timedelta(days=1)).isoformat() + 'T00:00:00Z',
         'value': 10 / .99 ** (len(dates) - 1 - i) if t == 'A' else 10}
        for i, d in enumerate(dates)]} for t in q}
    evidence = historical_var(json.dumps({'series': series}).encode(), decision)
    assert evidence.horizon_sessions == 5 and evidence.confidence_pct == 95 and evidence.samples >= 60
    assert evidence.hold_var_rub == pytest.approx(100 * (1 - .99 ** 5))
    assert evidence.rebalance_var_rub == pytest.approx(40 * (1 - .99 ** 5))
    series['A']['rows'] = series['A']['rows'][-30:]
    with pytest.raises(ValueError, match='at least 60'):
        historical_var(json.dumps({'series': series}).encode(), decision)
