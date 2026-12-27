"""Historical case runner: verified inputs, sealed simulation, separate scoring."""

import argparse
import json
from datetime import date
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, build_opener
from uuid import uuid4

from fed_replay import run as fed
from fed_replay import stage_review

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / 'services/review-agent/historical/v1/scenarios.json'
ARCHIVE = ROOT / 'docs/research/fed-replay-2022'
FRED_URL = 'https://alfred.stlouisfed.org/graph/alfredgraph.csv'
PINS = {
    'index_history': ('NASDAQ100', 'NASDAQ100.csv', '2022-03-15', '2018-01-01', '2022-03-15',
                      'd5c9d863e2d1c4e11f76f1b0aff314b13a1931b3934257198ff937171833494d'),
    'yield_history': ('DGS2', 'DGS2.csv', '2022-03-15', '2018-01-01', '2022-03-15',
                      '774a5ebc862cbe99730c25a022c55b528bdc6734d55e7e2feffbbf816b936e43'),
    'evaluation': ('NASDAQ100', 'observed.csv', '2022-09-19', '2022-03-15', '2022-09-16',
                   'e8278ebeb148f9a629dc24a13b4555f8ca215c345d2f0ab3cc69c3652826c571'),
    'btc_history': ('CBBTCUSD', 'CBBTCUSD.pit.csv', '2024-01-09', '2018-01-01', '2024-01-09',
                    '2cc58fb40647cdca7276302a2b7e414426054a2ee596ac5e169ec17734647bee'),
    'boj_fx_history': ('DEXJPUS', 'DEXJPUS.pit.csv', '2024-07-30', '2018-01-01', '2024-07-30',
                       '357c1f9caa128701044cf5a2544064fc76e74f6e9e4ce386ae7bc82719b3f259'),
    'boj_us_yield': ('DGS2', 'DGS2.pit.csv', '2024-07-30', '2018-01-01', '2024-07-30',
                     'b7d2e438f77e1a0eb509340e3aa9e662b5fc93b64ee5906b1491d54f05fddfcd'),
}
ROUTES = {fed.CASE_ID: ('index_history', 'yield_history'), 'spot-etf-bitcoin': ('btc_history',),
          'boj-hike-usdjpy': ('boj_fx_history', 'boj_us_yield')}
UNITS = {'NASDAQ100': 'index_points', 'DGS2': 'percent', 'CBBTCUSD': 'USD/BTC', 'DEXJPUS': 'JPY/USD'}
MAX_INPUT_BYTES = 1 << 20


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url):
    with build_opener(NoRedirect()).open(url, timeout=15) as result:
        return result.read(MAX_INPUT_BYTES + 1)


def verified_row(key, origin, *, downloader=fetch):
    series, filename, vintage, first, last, expected_sha = PINS[key]
    url = f'{FRED_URL}?id={series}&cosd={first}&coed={last}&vintage_date={vintage}'
    if origin == 'live':
        raw = downloader(url)
    elif origin == 'archive':
        store = ARCHIVE if not filename.endswith('.pit.csv') else ARCHIVE.with_name('historical-audit')
        with (store / filename).open('rb') as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
    else:
        raise ValueError('unknown source mode')
    if len(raw) > MAX_INPUT_BYTES or fed.sha(raw) != expected_sha:
        raise ValueError(f'{series}: exact vintage digest did not match the reviewed archive')
    rows = fed.alfred_rows(raw, series, vintage, first, last)
    return filename, raw, {'dataset': f'alfred.{series}', 'vintage': vintage, 'url': url, 'sha256': expected_sha,
                           'source_unit': UNITS[series], 'last_observation': max(rows), 'rows': len(rows), 'origin': origin}


def case_plan(case):
    plan = {key: case[key] for key in ('id', 'event', 'shock', 'as_of', 'event_date', 'instrument', 'unit', 'horizon')}
    if not date.fromisoformat(plan['as_of']) < date.fromisoformat(plan['event_date']):
        raise ValueError('event must follow its historical cutoff date')
    plan['requirements'] = [{'kind': 'observation', 'query': query} for query in case['required_inputs']]
    plan['requirements'].append({'kind': 'model', 'query': case['missing_mechanism']})
    recoverable = [{'kind': 'observation', 'dataset': f'alfred.{PINS[key][0]}', 'vintage': PINS[key][2],
                    'unit': UNITS[PINS[key][0]], 'key': key} for key in ROUTES.get(plan['id'], ())]
    if plan['id'] == fed.CASE_ID:
        plan['requirements'] = recoverable
        plan['requirements'].extend([{'kind': 'model', 'role': fed.ROLE}, {'kind': 'shock_parameter',
            'parameter': 'yield_shock_ratio', 'basis': 'illustrative', 'sensitivity_bp': [-25, 0, 25], 'main_bp': 25}])
    else:
        plan['requirements'].extend(recoverable)
    return plan


def journal(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_bytes(fed.encoded(value))
    tmp.replace(path)


def prepare(work, plan, source, qualification):
    path = work / 'status.json'
    row = json.loads(path.read_bytes()) if path.exists() else {'run_id': str(uuid4()), 'plan': plan, 'source': source,
                                                               'qualification': qualification}
    if (row['plan'], row['source'], row['qualification']) != (plan, source, qualification):
        raise ValueError('cannot resume an existing run with different inputs')
    if row.get('state') in ('sealed', 'blocked_unsupported_adapter', 'blocked_missing_model'):
        return row
    routes = ROUTES.get(plan['id'], ())
    if not routes:
        row.update(state='blocked_unsupported_adapter', blocker='No verified data adapter or executable historical route for this case.')
        journal(path, row)
        return row
    config = json.loads((fed.HERE / 'experiment.json').read_bytes())
    if plan['id'] == fed.CASE_ID and (plan['as_of'], plan['event_date'], plan['instrument'], plan['unit'], plan['horizon']) != (
            config['as_of'], config['event_date'], config['portfolio']['instrument'], config['portfolio']['unit'], '6M'):
        raise ValueError('historical scenario does not match the admitted pilot contract')
    row.pop('blocker', None)
    row.update(state='collecting_data')
    journal(path, row)
    with TemporaryDirectory() as temp:
        source_dir = Path(temp)
        evidence = []
        try:
            for key in routes:
                if PINS[key][2] > plan['as_of']:
                    raise ValueError('input vintage exceeds historical cutoff')
                filename, raw, trace = verified_row(key, source)
                (source_dir / filename).write_bytes(raw)
                evidence.append(trace)
        except (URLError, TimeoutError, ValueError, OSError) as exc:
            row.update(state='data_pending' if isinstance(exc, (URLError, TimeoutError)) else 'data_rejected',
                       blocker=type(exc).__name__, observations=evidence)
            journal(path, row)
            return row
        if plan['id'] != fed.CASE_ID:
            blocker = ('No PIT estimate of net ETF inflows or admitted price response.' if plan['id'] == 'spot-etf-bitcoin'
                       else 'Exact cutoff FX mark and JGB vintages unavailable; no admitted spread-to-FX model.')
            row.update(state='blocked_missing_model', blocker=blocker, observations=evidence)
            journal(path, row)
            return row
        row.update(state='qualifying_module', observations=evidence)
        journal(path, row)
        if qualification == 'fresh':
            try:
                stage_review.run(source_dir, origin_run_id=row['run_id'])
                if json.loads((source_dir / 'admission.json').read_bytes())['origin_run_id'] != row['run_id']:
                    raise RuntimeError('Registry origin does not match the historical run')
            except (CalledProcessError, RuntimeError) as exc:
                message = getattr(exc, 'stderr', '') or ''
                row.update(state='module_qualification_failed', blocker=(
                    'upstream_rate_limit' if 'RESOURCE_EXHAUSTED' in message else
                    'qualification_service_unavailable' if 'unavailable historical qualification service' in message
                    else type(exc).__name__))
                journal(path, row)
                return row
        else:
            for name in ('module.yaml', 'admission.json'):
                (source_dir / name).write_bytes((ARCHIVE / name).read_bytes())
        manifests = {}
        for shock in (-25, 25):
            directory = work / f'{shock:+d}bp'
            fed.run(source_dir, directory, config={**config, 'conditional_shock_bp': shock})
            manifests[str(shock)] = fed.sha((directory / 'run.json').read_bytes())
    row.update(state='sealed', artifacts=manifests, independent_admission=(
        'fresh_run_scoped' if qualification == 'fresh' else 'archived_run_scoped_evidence_not_a_new_registry_admission'))
    journal(path, row)
    return row


def score(work, row, source):
    if row['state'] != 'sealed':
        return None
    if set(row['artifacts']) != {'-25', '25'}:
        raise ValueError('missing frozen sensitivity branch')
    for variant, expected in row['artifacts'].items():
        directory = work / f'{int(variant):+d}bp'
        raw = (directory / 'run.json').read_bytes()
        if fed.sha(raw) != expected:
            raise ValueError('sealed manifest changed before evaluation')
        for name, output_sha in json.loads(raw)['output_sha256'].items():
            if fed.sha((directory / f'{name}.json').read_bytes()) != output_sha:
                raise ValueError('sealed output changed before evaluation')
    filename, raw, evidence = verified_row('evaluation', source)
    results = {}
    with TemporaryDirectory() as temp:
        actual = Path(temp) / filename
        actual.write_bytes(raw)
        for variant in (-25, 25):
            directory = work / f'{variant:+d}bp'
            fed.evaluate(directory, actual, PINS['evaluation'][2])
            report = json.loads((directory / 'evaluation.json').read_bytes())
            results[str(variant)] = {name: rows[-1] for name, rows in report['checkpoints'].items()}
            results[str(variant)]['mae_pp'] = report['mae_pp_excluding_anchor']
    return {'source': evidence, 'checkpoints': results, 'main_shock_bp': 25}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('simulate', 'evaluate'))
    parser.add_argument('output', type=Path)
    parser.add_argument('--case', help='Exact case id from the historical catalog; default is all nine')
    parser.add_argument('--source', choices=('live', 'archive'), required=True)
    parser.add_argument('--qualification', choices=('fresh', 'archived'), default='fresh')
    args = parser.parse_args()
    plans = [case_plan(row) for row in json.loads(CORPUS.read_bytes()) if args.case in (None, row['id'])]
    if not plans:
        parser.error('unknown case')
    rows = []
    for plan in plans:
        work = args.output / plan['id']
        if args.stage == 'simulate':
            work.mkdir(parents=True, exist_ok=True)
            row = prepare(work, plan, args.source, args.qualification)
        else:
            row = json.loads((work / 'status.json').read_bytes())
            if row['plan'] != plan:
                raise ValueError('historical plan changed after simulation')
            row['evaluation'] = score(work, row, args.source)
        rows.append(row)
    journal(args.output / f'{args.stage}.json', rows)
    print(json.dumps({row['plan']['id']: row['state'] for row in rows}, ensure_ascii=False))
    return int(any(row['state'] not in {'sealed', 'blocked_unsupported_adapter', 'blocked_missing_model'} for row in rows))


if __name__ == '__main__':
    raise SystemExit(main())
