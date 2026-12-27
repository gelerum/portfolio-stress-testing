import json
from datetime import UTC, date, datetime, timedelta

import historical_source_probe as probe
import historical_source_run as market
import pytest


def test_every_hypothesis_searches_price_and_mechanism_and_attempts_sources():
    seen = []

    def fallback(query):
        seen.append(query)
        return {'links': ['https://localhost/stats', 'https://www.sec.gov/pub', 'https://evil.example/very'], 'error': None}

    result = probe.discover(searcher=lambda tasks: {}, fallback=fallback,
                            inspector=lambda url: {'url': url, 'status': 'unverified_candidate'})
    assert len(result) == 9 and len(set(seen)) == 18
    for row in result.values():
        assert {a['role'] for a in row['search_attempts']} == {'price', 'mechanism'}
        assert {a['provider'] for a in row['search_attempts']} == {'bing_rss'}
        assert all(probe.approved_url(a['url']) for a in row['source_attempts'])
    assert not probe.approved_url('https://www.sec.gov:8443/path')
    assert not probe.approved_url('https://www.sec.gov@evil.example/path')


def test_chart_rejects_future_rows_and_does_not_infer_futures_settlement():
    day = date(2025, 1, 24)
    source = {'meta': {'symbol': 'NVDA', 'currency': 'USD', 'dataGranularity': '1d',
                       'instrumentType': 'EQUITY', 'exchangeTimezoneName': 'UTC'},
              'timestamp': [int(datetime(2025, 1, 25, tzinfo=UTC).timestamp())],
              'indicators': {'quote': [{'close': [10]}]}}
    with pytest.raises(ValueError, match='after requested'):
        market.chart_marks(json.dumps({'chart': {'result': [source]}}), 'NVDA', 'USD', day, day)
    source['meta']['symbol'] = 'ZWU23.CBT'
    with pytest.raises(ValueError, match='price convention'):
        market.chart_marks(json.dumps({'chart': {'result': [source]}}), 'ZWU23.CBT', 'USD', day, day)


def test_control_sealed_before_actual_fetch_and_labeled_separately(tmp_path, monkeypatch):
    case = next(c for c in json.loads(market.runner.CORPUS.read_bytes()) if c['id'] == 'svb-kre')
    cutoff = date.fromisoformat(case['as_of'])
    end = cutoff + timedelta(days=5)
    prices = {cutoff - timedelta(days=i): 100 + i * 0.1 for i in range(120)}
    monkeypatch.setattr(market, 'training', lambda *_: (prices, {'source': 'fixture'}))

    def later(*_):
        sealed = json.loads((tmp_path / 'control-before-actual.json').read_text())
        assert 'observed_return_pct' not in sealed
        assert sealed['scope'] == 'market_risk_control_not_an_event_model'
        return {cutoff: 100, end: 99}, {'source': 'evaluation-fixture'}

    monkeypatch.setattr(market, 'actual', later)
    report = market.control(case, end.isoformat(), tmp_path)
    assert report['state'] == 'retrospective_control_scored'
    assert report['flat_error_pp'] == pytest.approx(1.0)
