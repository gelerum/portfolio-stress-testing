"""Three bounded historical review rounds; never select a model by the scored outcome."""

import argparse
import gzip
import json
from math import isclose, isfinite
from pathlib import Path
from statistics import linear_regression, mean

import historical_audit as audit
import historical_run as runner
from fed_replay import run as fed

THRESHOLD_PP = 10.0


def pre_event_validation(snapshot, horizon):
    _, _, rows = fed.training_pairs(snapshot, horizon)
    split = int(len(rows) * 0.8)
    training, validation = rows[:split], rows[split:]
    if len(training) < 30 or len(validation) < 20:
        raise ValueError('too few pre-event observations for validation')
    beta, _ = linear_regression([x for _, x, _ in training], [y for _, _, y in training])
    flat_mae = 100 * mean(abs(y) for _, _, y in validation)
    model_mae = 100 * mean(abs(beta * x - y) for _, x, y in validation)
    return {'sessions': horizon, 'train_rows': len(training), 'validation_rows': len(validation),
            'train_through': training[-1][0], 'validation_from': validation[0][0],
            'validation_through': validation[-1][0], 'training_beta': beta, 'flat_mae_pp': flat_mae,
            'model_mae_pp': model_mae, 'beats_flat': model_mae < flat_mae,
            'scope': 'conditional on observed contemporaneous yield changes; not an event forecast'}


def assess(stress, base):
    error, benchmark = stress['error_percentage_points'], base['error_percentage_points']
    if not isfinite(error) or not isfinite(benchmark):
        raise ValueError('nonfinite score')
    return {'calculated_return_pct': stress['forecast_return_pct'], 'actual_return_pct': stress['observed_return_pct'],
            'error_pp': error, 'abs_error_pp': abs(error), 'flat_abs_error_pp': abs(benchmark),
            'above_threshold': abs(error) > THRESHOLD_PP, 'beats_flat': abs(error) < abs(benchmark)}


def check_engine_contract(path):
    manifest = json.loads((path / 'run.json').read_bytes())
    origin = manifest['admission']
    if fed.sha((path / 'module.yaml').read_bytes()) != origin['sha256']:
        raise ValueError('independently reviewed module digest mismatch')
    fit = manifest['calibration']
    marks = {}
    for branch in ('base', 'stress'):
        raw = (path / f'{branch}.json').read_bytes()
        if fed.sha(raw) != manifest['output_sha256'][branch]:
            raise ValueError('sealed output changed')
        marks[branch] = json.loads(raw)['prices']
    config = manifest['experiment']
    day = config['as_of']
    anchor = fit['anchor']
    expected = anchor + anchor * fit['beta'] * config['conditional_shock_bp'] / 10_000
    if (marks['base'].keys() != marks['stress'].keys() or marks['base'][day] != anchor
            or marks['stress'][day] != anchor or not all(isclose(v, anchor) for v in marks['base'].values())
            or not all(isclose(v, expected) for d, v in marks['stress'].items() if d != day)):
        raise ValueError('Engine disagrees with independently calculated level shift')
    return {'module_sha256': origin['sha256'], 'points_reconciled': len(marks['stress']),
            'shock_basis': 'conditional, not a measured policy surprise', 'model_is_level_shift': True}


def search_summary(row):
    return {'id': row['plan']['id'], 'instrument': row['plan']['instrument'], 'state': row['state'],
            'observations': row.get('observations', []), 'blocker': row.get('blocker'),
            'requirements': row['plan']['requirements']}


def fixture_diagnostics(audit_path):
    fixture_results = json.loads((audit_path / 'sealed.json').read_bytes())
    return {case: [{'suite': report['suite'], 'passed': report['passed'], 'checks': len(report['cases'])}
                   for report in row['fixture_runs']] for case, row in fixture_results.items()}


def score_alternative(path, primary, source):
    if not (path / 'run.json').exists():
        config = json.loads((primary / 'run.json').read_bytes())['experiment']
        config.update(fit_sessions=5, minimum_pairs=120,
                      model='Non-overlapping five-session changes fitted before cutoff; same conditional level shift.')
        fed.run(primary, path, config=config)
    contract = check_engine_contract(path)
    snapshot = gzip.decompress((path / 'snapshot.json.gz').read_bytes())
    validation = pre_event_validation(snapshot, 5)
    # The existing formula and its exact admission come from the parent run;
    # this alternate calibration is explicitly research, not a new qualified model.
    _, raw, evidence = runner.verified_row('evaluation', source)
    actual = path / 'actual-after-seal.csv'
    actual.write_bytes(raw)
    fed.evaluate(path, actual, runner.PINS['evaluation'][2])
    scored = json.loads((path / 'evaluation.json').read_bytes())['checkpoints']
    return {'score': assess(scored['stress'][-1], scored['base'][-1]), 'contract': contract,
            'pre_event_validation': validation, 'evaluation_vintage': evidence,
            'status': 'research_alternative_not_selected_or_promoted'}


def run(output, source, qualification):
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    for case in json.loads(runner.CORPUS.read_bytes()):
        plan = runner.case_plan(case)
        work = output / 'cases' / plan['id']
        work.mkdir(parents=True, exist_ok=True)
        rows.append(runner.prepare(work, plan, source, qualification))
    primary_case = output / 'cases' / fed.CASE_ID
    primary = primary_case / '+25bp'
    fed_row = next(row for row in rows if row['plan']['id'] == fed.CASE_ID)
    scored = runner.score(primary_case, fed_row, source)
    main_score = assess(scored['checkpoints']['25']['stress'], scored['checkpoints']['25']['base']) if scored else None
    first = [{**search_summary(row), 'score': main_score if row is fed_row else None} for row in rows]
    runner.journal(output / 'iteration-1.json', first)

    audit_inputs = runner.ARCHIVE.with_name('historical-audit')
    audit_output = output / 'research-audit'
    audit.simulate_cases(audit_inputs, audit_output)
    fixtures = fixture_diagnostics(audit_output)
    second = [{**row, 'fixture_checks': fixtures.get(row['id'], [])} for row in first]
    first_fed = next(row for row in second if row['id'] == fed.CASE_ID)
    if main_score and main_score['above_threshold']:
        first_fed['engine_contract'] = check_engine_contract(primary)
        repeat = output / 'fed-module-recheck'
        fed.run(primary, repeat)
        if any((primary / name).read_bytes() != (repeat / name).read_bytes()
               for name in ('run.json', 'base.json', 'stress.json')):
            raise ValueError('repeated Engine execution did not reproduce the primary result')
        first_fed['engine_replay_byte_identical'] = True
        snapshot = gzip.decompress((primary / 'snapshot.json.gz').read_bytes())
        first_fed['pre_event_validation'] = pre_event_validation(snapshot, 1)
        first_fed['diagnosis'] = ['module executed its formula', 'market surprise not measured',
                                  'short-horizon association extrapolated to a six-month constant level']
    runner.journal(output / 'iteration-2.json', second)

    audit.evaluate(audit_inputs, audit_output)
    research = json.loads((audit_output / 'evaluation.json').read_bytes())
    third = [{**row, 'score': row['score'], 'case_change': 'no admitted event-to-price chain available'} for row in second]
    for row in third:
        case = row['id']
        if case in research:
            audit_row = research[case]
            row['fact_check'] = {'source': audit_row['actual_external_source'], 'catalog': audit_row['catalog_check'],
                                 'matched_checkpoints': len(audit_row['independent_checkpoints'])}
        if case == 'spot-etf-bitcoin':
            row['control_only_error_pp'] = research[case]['hold_final_error_pp']
            row['case_change'] = 'observed BTC verified; tried flat control, not an ETF-flow model'
        elif case == 'boj-hike-usdjpy':
            fx = research[case]['fx_research_older_anchor']
            row['research_only_error_pp'] = {day: 100 * (m['stress'] - m['actual']) / m['hold'] for day, m in fx.items()}
            row['case_change'] = 'ran conditional spread-to-FX sensitivity; exact anchor, JGB vintage and admission still missing'
        elif case == fed.CASE_ID and main_score and main_score['above_threshold']:
            row['alternative'] = score_alternative(output / 'fed-5-session-alternative', primary, source)
            row['case_change'] = 'changed calibration horizon only; did not change surprise size or choose by realised result'
    runner.journal(output / 'iteration-3.json', third)
    return {'threshold_abs_pp': THRESHOLD_PP, 'final': third, 'iterations': 3,
            'disclaimer': 'Repeated historical cases are not untouched validation samples; no web/queue changes.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--source', choices=('live', 'archive'), required=True)
    parser.add_argument('--qualification', choices=('fresh', 'archived'), default='fresh')
    args = parser.parse_args()
    result = run(args.output, args.source, args.qualification)
    runner.journal(args.output / 'summary.json', result)
    for row in result['final']:
        print(row['id'], row['state'], (row['score'] or {}).get('error_pp'))
    return int(any(row['state'] in {'module_qualification_failed', 'data_pending', 'data_rejected'}
                   for row in result['final']))


if __name__ == '__main__':
    raise SystemExit(main())
