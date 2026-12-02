from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from bond_evidence import BondEvidenceUnavailable, dirty_mark_rub, load_bond_evidence

PATH = Path(__file__).with_name('fixtures') / 'bond-evidence/RU000A107RZ0.json'
SHA = '05d9fa6b5684580ed45399fad38753b18e5cb318db8f117fbde65278b9525ac2'


def test_contractual_capture_is_not_backdated_to_mark():
    with pytest.raises(BondEvidenceUnavailable, match='cutoff'):
        load_bond_evidence(PATH, isin='RU000A107RZ0', as_of=datetime.fromisoformat('2026-11-27T23:59:59Z'), sha256=SHA)
    cutoff = datetime.fromisoformat('2026-12-02T06:14:54Z')
    evidence = load_bond_evidence(PATH, isin='RU000A107RZ0', as_of=cutoff, sha256=SHA)
    assert dirty_mark_rub(evidence) == Decimal('782.55')
    assert evidence['coupons'][0]['record_date'] == '2026-12-24'
    assert evidence['principal'][0]['rub_per_bond'] == '1000'
    assert evidence['schedule_status'] == 'contractual_not_payment_confirmation'
    with pytest.raises(BondEvidenceUnavailable, match='digest'):
        load_bond_evidence(PATH, isin='RU000A107RZ0', as_of=cutoff, sha256='0' * 64)
    with pytest.raises(BondEvidenceUnavailable, match='identity'):
        load_bond_evidence(PATH, isin='another', as_of=cutoff, sha256=SHA)
    evidence['mark']['num_trades'] = 0
    with pytest.raises(BondEvidenceUnavailable, match='traded close'):
        dirty_mark_rub(evidence)
