import io
import json

from datetime import UTC, datetime
from threading import Event
from unittest.mock import Mock

import pytest

from company_profile import select_profiles, validate_profile
from profile_fetch import MoexMetadata, ProfileQueue


def test_ofz_uses_stock_bonds_board_and_captures_metadata_without_backdating():
    ticker = 'SU26238RMFS4'
    data = {
        'description': {'columns': ['name', 'value'], 'data': list({
            'SECID': ticker, 'GROUP': 'stock_bonds', 'TYPE': 'ofz_bond', 'ISIN': 'RU000A1038V6',
            'EMITTER_ID': '1228', 'NAME': 'ОФЗ 26238', 'MATDATE': '2041-05-15', 'FACEVALUE': '1000', 'COUPONPERCENT': '7.1',
        }.items())},
        'boards': {'columns': ['secid', 'engine', 'market'], 'data': [[ticker, 'stock', 'bonds']]},
    }
    opener = Mock()
    opener.open.side_effect = lambda *a, **k: io.BytesIO(json.dumps(data).encode())
    provider = MoexMetadata(opener=opener)
    before = datetime.now(UTC).isoformat()
    p = provider('ofz-uid', ticker, 'bond')
    validate_profile(p)
    assert p['factors'] == {}
    assert p['market_metadata']['moex_emitter_id'] == '1228'
    with pytest.raises(ValueError, match='MOEX issuer'):
        validate_profile({**p, 'source_url': 'https://example.com/issuer'})
    assert p['market_metadata']['coupon_percent'] == '7.1'
    assert p['market_metadata']['maturity_date'] == '2041-05-15'
    positions = [{'instrument_uid': 'ofz-uid', 'ticker': ticker, 'instrument_type': 'bond'}]
    assert not select_profiles([p], positions, before)
    assert select_profiles([p], positions, p['available_at']) == {'ofz-uid': p}
    assert provider('ofz-uid', ticker, 'share') is None
    opener.open.assert_called_with(p['source_url'], timeout=5)


def test_queue_deduplicates_and_does_not_fetch_known_instruments():
    started, release = Event(), Event()
    store = Mock()
    store.exists.side_effect = lambda uid: uid == 'known'

    def fetch(uid, ticker, kind):
        started.set()
        assert release.wait(3)
        return {'instrument_uid': uid, 'ticker': ticker, 'instrument_type': kind}

    provider = Mock(side_effect=fetch)
    queue = ProfileQueue(store, provider)
    queue.submit('wanted', 'LKOH', 'share')
    try:
        assert started.wait(3)
        queue.submit('wanted', 'LKOH', 'share')
        queue.submit('known', 'SIBN', 'share')
    finally:
        release.set()
    queue.jobs.join()
    queue.submit('wanted', 'LKOH', 'share')
    queue.jobs.join()
    provider.assert_called_once_with('wanted', 'LKOH', 'share')
    store.ingest_if_missing.assert_called_once_with({'instrument_uid': 'wanted', 'ticker': 'LKOH', 'instrument_type': 'share'})
