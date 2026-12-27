import gzip
import json
from pathlib import Path

import historical_iterations as rounds
import pytest
from fed_replay import run as fed

ARCHIVE = Path(__file__).resolve().parents[1] / 'docs/research/fed-replay-2022'


def test_score_uses_absolute_percentage_points_and_strict_threshold():
    stress = {'error_percentage_points': -10, 'forecast_return_pct': -8, 'observed_return_pct': 2}
    base = {'error_percentage_points': -2}
    assert not rounds.assess(stress, base)['above_threshold']
    assert rounds.assess({**stress, 'error_percentage_points': -10.01}, base)['above_threshold']
    assert not rounds.assess(stress, base)['beats_flat']


def test_validation_is_strictly_pre_event_and_disjoint():
    snapshot = gzip.decompress((ARCHIVE / 'snapshot.json.gz').read_bytes())
    for horizon in (1, 5):
        result = rounds.pre_event_validation(snapshot, horizon)
        assert result['train_through'] < result['validation_from'] <= result['validation_through'] <= '2022-03-15'
    _, _, daily = fed.training_pairs(snapshot)
    _, _, weekly = fed.training_pairs(snapshot, horizon=5)
    assert len(weekly) < len(daily) and all(week[0] <= '2022-03-15' for week in weekly)


def test_module_contract_reconciles_exact_artifacts_and_rejects_tampering(tmp_path):
    for name in ('run.json', 'base.json', 'stress.json', 'module.yaml'):
        (tmp_path / name).write_bytes((ARCHIVE / name).read_bytes())
    assert rounds.check_engine_contract(tmp_path)['points_reconciled'] == 186
    stress = json.loads((tmp_path / 'stress.json').read_bytes())
    stress['prices']['2022-09-16'] = 1
    (tmp_path / 'stress.json').write_bytes(fed.encoded(stress))
    with pytest.raises(ValueError, match='changed'):
        rounds.check_engine_contract(tmp_path)
