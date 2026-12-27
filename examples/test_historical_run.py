import json
from urllib.error import URLError

import historical_run as runner
import pytest


def plan(case_id):
    return runner.case_plan(next(case for case in json.loads(runner.CORPUS.read_bytes()) if case['id'] == case_id))


def test_exact_vintage_digest_rejects_changed_provider():
    with pytest.raises(ValueError, match='digest'):
        runner.verified_row('index_history', 'live', downloader=lambda url: b'wrong')


def test_unsupported_case_does_not_invent_data_or_model(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('unconfigured data request')

    monkeypatch.setattr(runner, 'verified_row', forbidden)
    row = runner.prepare(tmp_path, plan('deepseek-nvda'), 'archive', 'archived')
    assert row['state'] == 'blocked_unsupported_adapter'
    assert runner.score(tmp_path, row, 'archive') is None


def test_partial_adapter_recovers_data_and_names_missing_model(tmp_path):
    row = runner.prepare(tmp_path, plan('spot-etf-bitcoin'), 'archive', 'archived')
    assert row['state'] == 'blocked_missing_model'
    assert row['observations'][0]['dataset'] == 'alfred.CBBTCUSD'
    assert row['observations'][0]['last_observation'] == '2024-01-09'
    assert runner.score(tmp_path, row, 'archive') is None


def test_resume_preserves_identity_and_separates_future_prices(tmp_path, monkeypatch):
    actual = runner.verified_row
    called = []

    def load(key, origin):
        called.append(key)
        if len(called) == 1:
            raise URLError('temporary failure')
        return actual(key, 'archive')

    monkeypatch.setattr(runner, 'verified_row', load)
    proposal = plan(runner.fed.CASE_ID)
    pending = runner.prepare(tmp_path, proposal, 'live', 'archived')
    assert pending['state'] == 'data_pending'
    assert runner.score(tmp_path, pending, 'archive') is None
    sealed = runner.prepare(tmp_path, proposal, 'live', 'archived')
    assert sealed['state'] == 'sealed' and sealed['run_id'] == pending['run_id']
    assert called == ['index_history', 'index_history', 'yield_history']
    scored = runner.score(tmp_path, sealed, 'archive')
    assert called[-1] == 'evaluation'
    assert scored['checkpoints']['25']['stress']['error_percentage_points'] == pytest.approx(14.60376)
    (tmp_path / '+25bp/stress.json').write_text('{}')
    with pytest.raises(ValueError, match='sealed output'):
        runner.score(tmp_path, sealed, 'archive')
    assert called.count('evaluation') == 1
