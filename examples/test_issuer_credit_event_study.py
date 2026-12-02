import hashlib
import json
from pathlib import Path

import pytest
from issuer_credit_event_study import marks, study

ARTIFACTS = Path(__file__).resolve().parents[1] / 'docs/research/artifacts/issuer-credit-event-study'


def test_frozen_iss_capture_replays_exactly():
    raw = (ARTIFACTS / 'inputs.json').read_bytes()
    reported = json.loads((ARTIFACTS / 'results.json').read_bytes())
    assert reported.pop('inputs_sha256') == hashlib.sha256(raw).hexdigest()
    result = study(json.loads(raw))
    assert result == reported
    assert result['common_sessions'] == 484
    for step, expected in (('one_session', 13), ('two_sessions', 9)):
        adj = result['summary'][step]['calendar']['ex_sector_pp']
        assert (adj['n'], adj['positive']) == (24, expected)


def test_session_mapping_benchmark_and_missing_spread():
    days = ('2025-01-03', '2025-01-06', '2025-01-07', '2025-01-08', '2025-01-09')
    closes = {'share': (100, 110, 99, 99, 99), 'bond': (90, 90, 90, 90, 90),
              'market': (100, 105, 105, 105, 105), 'sector': (100, 100, 100, 100, 100)}
    series = {key: [{'TRADEDATE': date, 'CLOSE': close, 'NUMTRADES': 1, 'ZSPREAD': None}
                    for date, close in zip(days, values, strict=True)] for key, values in closes.items()}
    data = {'series': series, 'scheduled_dates': ['2025-01-04'], 'paid_disclosure': [], 'late_disclosure': []}
    result = study(data)
    row, = result['events']
    assert row['t0'] == '2025-01-06' and row['shift_calendar_days'] == 2
    assert row['one_session']['ex_market_pp'] == pytest.approx(5)
    assert row['two_sessions']['ex_market_pp'] == pytest.approx(-6)
    assert row['one_session']['zspread_change'] is None
    assert result['summary']['one_session']['calendar']['zspread_change'] == {'n': 0}
    assert result['summary']['one_session']['controls']['ex_market_pp']['n'] == 2
    with pytest.raises(ValueError, match='timestamp'):
        study({**data, 'late_disclosure': [{'date': '2025-01-04'}]})


def test_zero_trade_and_duplicate_close():
    row = {'TRADEDATE': '2025-01-03', 'CLOSE': 100, 'NUMTRADES': 0}
    assert marks([row], traded=True) == {}
    with pytest.raises(ValueError, match='duplicate'):
        marks([row, {**row, 'NUMTRADES': 1}], traded=True)
