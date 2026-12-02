import json
import os

import grpc
import pytest
from issuer_credit_demo import ISIN, encoded, run


@pytest.mark.parametrize('storage', ['memory', 'postgres'])
def test_issuer_credit_reports_separate_assumptions_and_holdings(tmp_path, storage):
    options = {}
    if storage == 'postgres':
        from t_simulation_service.report_store import ReportStore

        password = os.getenv('ISSUER_CREDIT_TEST_PG_PASSWORD')
        if not password or os.getenv('PGDATABASE') != 'issuer_credit_test':
            pytest.skip('set opt-in password and libpq settings for the isolated issuer_credit_test database')
        def store_factory():
            store = ReportStore(password)
            store.initialize()
            return store

        options['store_factory'] = store_factory
    spread, joint, default = run(tmp_path, **options)
    totals = []
    for report, expected in zip((spread, joint, default), ((-103.512843, 0), (-103.512843, -2969),
                                                          (-19127.5, -7422.5)), strict=True):
        assert report.coverage.modeled_positions == report.coverage.total_positions == 2
        assert report.coverage.comparison_dates == 1
        assert report.contribution_date == '2026-12-03'
        points = {p.ticker: p.delta_rub for p in report.positions}
        assert points == pytest.approx({ISIN: expected[0], 'SMLT': expected[1]})
        day, = report.series
        assert day.base_rub == pytest.approx(68817.5)
        assert day.delta_rub == pytest.approx(sum(expected))
        totals.append(report.passport.snapshot_sha256)
    assert len(set(totals)) == 1 and totals[0]


@pytest.mark.parametrize('bad', ['wrong_quantity', 'unknown_bond', 'future_values'])
def test_issuer_credit_report_fails_closed(tmp_path, bad):
    def amend(history, manifest):
        if bad == 'future_values':
            doc = json.loads(history.read_bytes())
            for version, in doc['series'].values():
                version['observations'][0][2] = '2026-12-03'
            history.write_bytes(encoded(doc))
        else:
            doc = json.loads(manifest.read_bytes())
            for entry in doc['scenarios']:
                if bad == 'wrong_quantity':
                    entry['base']['drivers'][f'quantity_{ISIN}']['default'] = 51
                else:
                    entry['modeled_bonds'] = ['UNKNOWN']
            manifest.write_bytes(encoded(doc))

    with pytest.raises(grpc.RpcError) as error:
        run(tmp_path, amend=amend)
    assert error.value.code() == grpc.StatusCode.FAILED_PRECONDITION