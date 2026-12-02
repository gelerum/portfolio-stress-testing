from company_profile import select_profiles
from scenario_discovery.scenarios.factors import context_for


def test_credit_context_links_share_and_bond_only_with_asof_issuer_evidence():
    inputs = [
        ('SMLT', 'share', 'common_share', '9848'),
        ('RU000A107RZ0', 'bond', 'exchange_bond', '9848'),
        ('SU26238RMFS4', 'bond', 'ofz_bond', '1228'),
        ('OTHER', 'share', 'common_share', '555'),
    ]
    positions, profiles = [], []
    for i, (ticker, kind, security_type, emitter) in enumerate(inputs):
        uid = f'fixture-{i}'
        positions.append({'instrument_uid': uid, 'ticker': ticker, 'instrument_type': kind, 'weight': '0.25'})
        profiles.append({'instrument_uid': uid, 'ticker': ticker, 'instrument_type': kind,
                         'version': 1, 'available_at': '2026-12-02T06:00:00Z', 'factors': {},
                         'source_url': f'https://iss.moex.com/iss/securities/{ticker}.json',
                         'market_metadata': {'isin': ticker, 'name': 'Похожее название',
                                             'security_type': security_type, 'moex_emitter_id': emitter}})
    portfolio = {'positions': positions}
    before = select_profiles(profiles, positions, '2026-12-02T05:59:59Z')
    assert 'issuer_credit' not in {f['id'] for f in context_for(portfolio, before)['factors']}
    after = select_profiles(profiles, positions, '2026-12-02T06:00:00Z')
    factors = {f['id']: f for f in context_for(portfolio, after)['factors']}
    assert factors['issuer_credit']['tickers'] == ['SMLT', 'RU000A107RZ0']
    assert factors['issuer_credit']['weight'] == 0.5
    assert factors['issuer_credit']['issuer_groups'] == [
        {'moex_emitter_id': '9848', 'shares': ['SMLT'], 'bonds': ['RU000A107RZ0']},
    ]
    assert factors['bond_rates']['tickers'] == ['RU000A107RZ0', 'SU26238RMFS4']
