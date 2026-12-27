import json
from copy import deepcopy

import pytest
from probe_historical_hypotheses import CASES, hypothesis, readback


def test_prompts_exclude_outcomes_and_model_hints():
    cases = json.loads(CASES.read_text(encoding='utf-8'))
    assert len({case['id'] for case in cases}) == 9
    for case in cases:
        text = hypothesis({**case, 'reported_return_pct': 'SECRET_RESULT', 'prices': ['SECRET_PRICE'],
                           'missing_mechanism': 'PRIVATE_MODEL_HINT'})
        assert len(text) <= 1000
        assert all(case[key] in text for key in ('event', 'as_of', 'event_date', 'instrument', 'horizon'))
        assert all(marker not in text for marker in ('SECRET_RESULT', 'SECRET_PRICE', 'PRIVATE_MODEL_HINT'))


def test_report_must_match_exact_run_and_input():
    saved = {'runId': 'one', 'scenarioId': 'custom-one', 'passport': {'selectionReason': 'exact'},
             'reportReceipt': 'never persist', 'series': []}
    assert 'reportReceipt' not in readback(saved, 'one', 2, 'exact')
    for key in ('runId', 'scenarioId', 'passport'):
        wrong = deepcopy(saved)
        wrong[key] = {'selectionReason': 'other'} if key == 'passport' else 'other'
        with pytest.raises(ValueError):
            readback(wrong, 'one', 2, 'exact')
