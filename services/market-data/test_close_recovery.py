from datetime import date

import pytest
import requests
from close_recovery import Store, fetch, work_once

DAY = date(2025, 11, 28)
CUTOFF = date(2025, 11, 29)
ROWS = '{"2025-11-27":"300","2025-11-28":"303"}'


def test_restart_deduplication_and_fencing(tmp_path):
    path = tmp_path / 'jobs.sqlite'
    store = Store(path)
    store.initialize()
    assert store.enqueue('SBER', DAY, DAY) == 'unsupported'
    assert store.enqueue('SBER', DAY, CUTOFF) == 'search'
    stale = store.claim('search', 10, 5)
    restored = Store(path)
    assert restored.enqueue('SBER', DAY, CUTOFF) == 'search'
    assert restored.claim('search', 14, 5) is None
    assert work_once(restored, 'search', clock=lambda: 16, reader=lambda *_: (ROWS, 'a' * 64))
    assert not restored.finish(stale, 16, ROWS, 'x' * 64)
    assert not restored.observations(CUTOFF)
    assert restored.enqueue('SBER', DAY, CUTOFF) == 'verify'
    assert work_once(Store(path), 'verify', clock=lambda: 17, reader=lambda *_: (ROWS, 'b' * 64))
    assert restored.enqueue('SBER', DAY, CUTOFF) == 'published'
    assert restored.claim('verify', 20, 5) is None
    assert len(restored.observations(DAY)['moex.close.SBER']) == 1
    _, last = restored.observations(CUTOFF)['moex.close.SBER']
    assert (last['value'], last['search_sha256'], last['verify_sha256']) == ('303', 'a' * 64, 'b' * 64)


def test_retry_and_disagreement_never_publish(tmp_path):
    store = Store(tmp_path / 'jobs.sqlite')
    store.initialize()
    store.enqueue('SBER', DAY, CUTOFF)

    def unavailable(*_):
        raise requests.Timeout()

    assert work_once(store, 'search', clock=lambda: 10, reader=unavailable)
    assert not work_once(store, 'search', clock=lambda: 11, reader=lambda *_: pytest.fail('backoff ignored'))
    assert work_once(store, 'search', clock=lambda: 12, reader=lambda *_: (ROWS, 'a' * 64))
    assert work_once(store, 'verify', clock=lambda: 13, reader=lambda *_: (ROWS.replace('303', '304'), 'b' * 64))
    assert store.enqueue('SBER', DAY, CUTOFF) == 'rejected'
    assert not store.observations(CUTOFF)


def test_source_parser_and_allowlist(monkeypatch):
    payload = (b'{"history":{"columns":["TRADEDATE","SECID","BOARDID","CLOSE","CURRENCYID"],'
               b'"data":[["2025-11-27","SBER","TQBR",300,"SUR"],["2025-11-28","SBER","TQBR",303.00,"RUB"]]},'
               b'"history.cursor":{"columns":["INDEX","TOTAL","PAGESIZE"],"data":[[0,2,100]]}}')

    class Response:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def iter_content(self, _):
            yield payload

    def get(url, **options):
        assert url.startswith('https://iss.moex.com/') and not options['allow_redirects']
        return Response()

    monkeypatch.setattr(requests, 'get', get)
    assert fetch('SBER', DAY)[0] == ROWS
    with pytest.raises(ValueError):
        fetch('SBMM', DAY)
    payload = payload.replace(b'"SUR"', b'"USD"')
    with pytest.raises(ValueError, match='currency'):
        fetch('SBER', DAY)
