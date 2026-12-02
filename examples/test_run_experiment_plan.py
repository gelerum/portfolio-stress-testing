import pytest
from experiment_template_selection import CASES, PORTFOLIOS, SOURCES, expected, score
from run_experiment_plan import eligible_mark, fit, pareto


def test_factor_vintage_is_eligible_only_after_publication_date():
    rows = [('2024-01-02', 80, '2024-01-02', '2024-01-04'),
            ('2024-01-02', 90, '2024-01-05', None),
            ('2024-01-06', 110, '2024-01-06', None)]
    assert eligible_mark(rows, '2024-01-05') == 80
    assert eligible_mark(rows, '2024-01-06') == 90
    assert eligible_mark(rows, '2024-01-07') == 110
    assert eligible_mark(rows, '2024-01-20') is None


def test_fit_excludes_held_out_and_late_labels():
    from datetime import date, timedelta

    rows = {}
    for i in range(130):
        d = (date(2024, 1, 1) + timedelta(days=i)).isoformat()
        x = i / 100, (-1)**i / 100
        rows[d] = {'x': x, 'y': 0.1 + 0.3*x[0] - 0.2*x[1], 'last_available': d}
    days = list(rows)
    rows[days[4]]['y'] = 1e6
    rows[days[5]].update(y=-1e6, last_available='2025-01-01')
    coefficients, n = fit(rows, '2024-06-01', {days[4]})
    assert n == 128
    assert coefficients['brent-fx'] == pytest.approx([0.1, 0.3, -0.2])


def test_pareto_keeps_tradeoffs_and_ties_not_dominated_rule():
    def row(value, drawdown):
        return {'end_rub': value, 'max_drawdown_pct': drawdown}

    assert pareto({'a': row(200, 8), 'b': row(190, 6), 'c': row(180, 8), 'd': row(190, 6)}) == ['a', 'b', 'd']


def test_offline_routing_scoring_validates_portfolio_source_and_multiplicity():
    rows = [{'portfolio': p, 'case': i, 'template': (target := expected(p, label)),
             'source': SOURCES.get(target, '')}
            for p in PORTFOLIOS for i, (_, label, _) in enumerate(CASES)]
    full = score(rows)
    assert full['positives'] == 20 and full['negatives'] == 80
    assert full['metrics']['model'] == {'correct_supported': 20, 'false_admissions': 0}
    assert full['metrics']['baseline'] == {'correct_supported': 4, 'false_admissions': 0}
    rows[0]['source'] = 'another-source'
    rows.append(rows[1])
    reduced = score(rows)
    assert reduced['metrics']['model']['correct_supported'] == 18
    assert reduced['missing_or_duplicate_rows'] == 1
