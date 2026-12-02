"""Run the SMLT / P13 credit stress locally through Planner, Market Data, Engine and saved reports."""

import argparse
import hashlib
import json
from contextlib import ExitStack
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import grpc
from bond_evidence import dirty_mark_rub, load_bond_evidence
from catalog import ISSUER_CREDIT_ARCHIVE
from google.protobuf.json_format import MessageToDict
from history import _write_history
from market_rpc import create_server as market_server
from scenario_runner import LIBRARY
from scenario_workflow import ScenarioAgent
from scenario_workflow import create_server as planner_server
from simulation_engine.server import create_server as engine_server
from t_simulation_service.server import create_server as simulation_server

ROOT = Path(__file__).resolve().parents[1]
ISIN = 'RU000A107RZ0'
BOND_SHA = '05d9fa6b5684580ed45399fad38753b18e5cb318db8f117fbde65278b9525ac2'
STOCK_SHA = '76fa235819dd4b4b75f0e55a8d2f5274023c1e6b98948db7d6db838f90dbee1b'
ASOF, MARK, START = '2026-12-02T23:59:59Z', '2026-11-27', '2026-12-03'
PILOT_DATASETS = {'equity_mark': ('pilot.moex.smlt_close', 'RUB'),
                  'bond_ytm_pct': ('pilot.moex.p13_calibrated_ytm', 'pct')}


def encoded(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def calibrate_yield(dirty, flows):
    def pv(y):
        return sum(amount / (1 + y) ** years for amount, years in flows)

    low, high = -.30, 20.
    if not pv(high) <= dirty <= pv(low):
        raise ValueError('dirty mark outside the calibration interval')
    for _ in range(80):
        mid = (low + high) / 2
        if pv(mid) > dirty:
            low = mid
        else:
            high = mid
    return (low + high) * 50


def prepare(folder):
    cutoff = datetime.fromisoformat(ASOF)
    evidence = load_bond_evidence(ROOT / f'services/market-data/fixtures/bond-evidence/{ISIN}.json',
                                  isin=ISIN, as_of=cutoff, sha256=BOND_SHA)
    src = (ROOT / 'docs/research/artifacts/issuer-credit-event-study/inputs.json').read_bytes()
    if hashlib.sha256(src).hexdigest() != STOCK_SHA:
        raise ValueError('unexpected equity evidence digest')
    stock = json.loads(src)
    if datetime.fromisoformat(stock['captured_at']) > cutoff:
        raise ValueError('equity evidence unavailable at cutoff')
    equity_row, = [r for r in stock['series']['share'] if r['TRADEDATE'] == MARK and r['NUMTRADES'] > 0]
    equity = equity_row['CLOSE']
    if evidence['mark']['trade_date'] != MARK or evidence['future_offers_in_capture']:
        raise ValueError('unsupported bond mark or future offer')
    dirty = float(dirty_mark_rub(evidence))
    flows = {}
    for item in evidence['coupons'] + evidence['principal']:
        day = date.fromisoformat(item['payment_date'])
        if day <= date.fromisoformat(START):
            raise ValueError('payment must follow pilot simulation day')
        flows[day] = flows.get(day, 0) + float(item['rub_per_bond'])
    flows = [(amount, (day - date.fromisoformat(MARK)).days / 365) for day, amount in sorted(flows.items())]
    (flow1, time1), (flow2, time2) = flows
    principal = float(evidence['mark']['outstanding_rub'])
    ytm = calibrate_yield(dirty, flows)

    history, portfolio, manifest = (folder / f'{label}.json' for label in ('market-history', 'portfolio', 'manifest'))
    metadata = {dataset: {**ISSUER_CREDIT_ARCHIVE[dataset],
                          'params': {'source_snapshot_sha256': STOCK_SHA if field == 'equity_mark' else BOND_SHA},
                          'source_url': stock['sources'][0]['url'] if field == 'equity_mark' else evidence['sources'][0],
                          'published_at': None}
                for field, (dataset, _) in PILOT_DATASETS.items()}
    _write_history(history, cutoff.date(), {dataset: [{**metadata[dataset],
                    'observations': [[MARK, {'equity_mark': equity, 'bond_ytm_pct': ytm}[field],
                                      cutoff.date().isoformat(), None]]}]
                    for field, (dataset, _) in PILOT_DATASETS.items()})

    equity_qty, bond_qty = 100, 50
    portfolio.write_bytes(encoded({'portfolio_snapshot_id': 'issuer-credit-pilot', 'synthetic_holdings': True,
        'valuation_currency': 'RUB', 'as_of': ASOF, 'total_positions_value': f'{equity * equity_qty + dirty * bond_qty:.2f}',
        'positions': [{'ticker': ticker, 'instrument_uid': 'pilot-' + ticker, 'instrument_type': kind,
                       'quantity_unit': 'security', 'quantity': str(qty), 'position_value_in_valuation_currency': f'{value:.2f}'}
                      for ticker, kind, qty, value in (('SMLT', 'share', equity_qty, equity * equity_qty),
                                                       (ISIN, 'bond', bond_qty, dirty * bond_qty))]}))
    fields, drivers = {}, {}

    def driver(name, unit, value, **bounds):
        fields[name] = {'kind': 'bool' if type(value) is bool else 'number', 'unit': unit, **bounds}
        drivers[name] = {'default': value}

    driver('quantity_SMLT', '1', equity_qty, minimum=0)
    driver(f'quantity_{ISIN}', '1', bond_qty, minimum=0)
    driver('equity_mark', 'RUB', 0, minimum=0)
    driver('equity_ratio', '1', 1, minimum=0, maximum=1)
    driver('bond_ytm_pct', 'pct', 0, minimum=-30, maximum=2000)
    driver('bond_yield_shock_bp', 'bp', 0, minimum=-1000, maximum=1000)
    driver('issuer_default', '1', False)
    driver('bond_recovery_pv_fraction', '1', 0, minimum=0, maximum=1)
    for n, u, v in [('bond_flow_1_rub', 'RUB', flow1), ('bond_flow_2_rub', 'RUB', flow2),
                    ('bond_flow_1_years', '1', time1), ('bond_flow_2_years', '1', time2),
                    ('bond_outstanding_rub', 'RUB', principal)]:
        driver(n, u, v, minimum=0)
    fields.update({key: {'kind': 'number', 'unit': '1' if key in {'bond_quantity', 'bond_discount_base'} else 'RUB',
                         'minimum': 0} for key in ('bond_quantity', 'bond_discount_base', 'bond_dirty_price_rub',
                         'bond_position_value_rub', 'bond_credit_price_rub', 'bond_credit_position_rub',
                         'position_value_SMLT', f'position_value_{ISIN}', 'portfolio_rub')})
    base = {'schema_version': '1', 'timeline': {'start': START, 'end': START}, 'fields': fields, 'drivers': drivers}
    modules = {name: (LIBRARY / f'{name}.v1.yaml').read_bytes()
               for name in ('fixed_bond_two_flows', 'bond_default_recovery', 'pilot_issuer_positions')}
    fixed = {'kind': 'portfolio', 'portfolio_snapshot_id': 'issuer-credit-pilot', 'modeled_bonds': [ISIN],
             'portfolio_sha256': hashlib.sha256(portfolio.read_bytes()).hexdigest(),
             'base': base, 'history_start': MARK, 'bindings': {},
             'source': 'MOEX ISS; учебный стресс одного эмитента',
             'source_ids': [f'moex:bond:{ISIN}:sha256:{BOND_SHA}', f'moex:equity:SMLT:sha256:{STOCK_SHA}'],
             'assumptions': ['Учебные позиции; котировки 27.11.2026 из архива, полученного 02.12.2026.',
                             'Моментальный стресс к исходной отметке: без переноса времени оценки или купонной выплаты.',
                             'Шок общей доходности, не изолированный кредитный спред. Реакция акции задана отдельно.'],
             'modules': [{'id': key, 'version': 1, 'sha256': hashlib.sha256(raw).hexdigest()} for key, raw in modules.items()],
             'market_baselines': {key: {'dataset': dataset, 'unit': unit, 'max_age_days': 7, 'drivers': [key]}
                                  for key, (dataset, unit) in PILOT_DATASETS.items()}}
    scenarios = []
    for name, title, shock in (
        ('yield', 'Доходность БО-П13 +1 000 б.п.', {'bond_yield_shock_bp': 1000}),
        ('joint', 'Доходность БО-П13 +1 000 б.п. и SMLT −10%', {'bond_yield_shock_bp': 1000, 'equity_ratio': .9}),
        ('default', 'Условный дефолт: PV взыскания 40%, SMLT −25%',
         {'issuer_default': True, 'bond_recovery_pv_fraction': .4, 'equity_ratio': .75}),
    ):
        scenarios.append({**fixed, 'scenario_id': 'issuer-credit-' + name, 'title': title,
                          'description': 'Раздельные заданные параметры стресса. Не прогноз и не факт дефолта.',
                          'stress_drivers': {key: {'default': value} for key, value in shock.items()}})
    manifest.write_bytes(encoded({'schema_version': 1, 'scenarios': scenarios}))
    (folder / 'catalog.json').write_bytes(encoded({
        'portfolioSnapshotId': 'issuer-credit-pilot', 'portfolioLabel': 'Учебный портфель: акция и облигация',
        'valuationDate': MARK, 'positionCount': 2, 'hasUnmodeledBonds': False,
        'candidates': [{'id': item['scenario_id'], 'title': item['title'], 'reason': item['description'],
                        'kind': item['kind'], 'endDate': START, 'available': False, 'instantaneous': True,
                        'pendingApproval': True} for item in scenarios],
    }))
    return history, portfolio, manifest, modules


class FixtureStore:
    def __init__(self):
        self.rows = {}

    def save(self, key, payload):
        if key in self.rows:
            return False
        self.rows[key] = payload
        return True

    def get(self, key):
        return self.rows.get(key)


def run(folder, *, amend=None, store_factory=FixtureStore):
    history, portfolio, manifest, modules = prepare(folder)
    if amend:
        amend(history, manifest)
    rp = grpc.protos('module_registry/v1/registry.proto')
    sp, sr = grpc.protos_and_services('scenario_agent/v1/scenario.proto')
    store = store_factory()

    class FixtureRegistry:
        def Resolve(self, request, **_):
            raw = modules[request.ref.id]
            if request.ref.version != 1 or request.ref.sha256 != hashlib.sha256(raw).digest():
                raise ValueError('fixture module identity mismatch')
            return rp.ModuleVersion(ref=request.ref, yaml=raw, status=rp.DEVELOPER_APPROVED)

    with ExitStack() as stack:
        stack.enter_context(patch.dict('os.environ', {'MARKET_DATA_HISTORY_PATH': str(history)}))

        def start(server, lifecycle=stack):
            port = server.add_insecure_port('127.0.0.1:0')
            server.start()
            lifecycle.callback(lambda: server.stop(0).wait())
            return lifecycle.enter_context(grpc.insecure_channel(f'127.0.0.1:{port}'))

        engine = grpc.services('engine_rpc/v1/engine.proto').SimulationEngineStub(start(engine_server('E' * 32)))
        market = grpc.services('market_data/v1/market.proto').MarketDataStub(start(market_server('M' * 32, 'Q' * 32)))
        agent = ScenarioAgent(None, portfolio, manifest, 'A' * 32, None, market=market,
                              probe_token='Q' * 32, plan_token='P' * 32)
        planner = grpc.services('result_delivery/v1/report.proto').ScenarioPlannerStub(start(planner_server(agent)))
        def start_runner(lifecycle, report_store):
            server = simulation_server(FixtureRegistry(), engine, 'S' * 32, 'R' * 32, 'E' * 32, store=report_store,
                                       market=market, market_token='M' * 32, planner=planner, plan_token='P' * 32,
                                       gateway_token='G' * 32)
            return sr.ScenarioRunnerStub(start(server, lifecycle))

        access = (('authorization', 'Bearer ' + 'G' * 32),)
        digest = hashlib.sha256(portfolio.read_bytes()).digest()
        reports = []
        with ExitStack() as first:
            runner = start_runner(first, store)
            for variant in ('yield', 'joint', 'default'):
                reports.append(runner.RunScenario(sp.RunScenarioRequest(scenario_id='issuer-credit-' + variant,
                    portfolio_snapshot_id='issuer-credit-pilot', portfolio_sha256=digest), metadata=access, timeout=15))
        with ExitStack() as restarted:
            runner = start_runner(restarted, store if store_factory is FixtureStore else store_factory())
            for report in reports:
                saved = runner.GetSavedReport(sp.SavedReportRequest(run_id=report.run_id, portfolio_sha256=digest),
                                              metadata=access, timeout=5)
                if saved != report:
                    raise ValueError('saved report differs after restart')
        return reports


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--export', type=Path, help='Create new directory with pinned deployment inputs only')
    args = parser.parse_args()
    if args.export:
        args.export.mkdir(mode=0o755)
        prepare(args.export)
        # This command exports only public educational inputs for non-root containers.
        for name in ('market-history.json', 'portfolio.json', 'manifest.json', 'catalog.json'):
            (args.export / name).chmod(0o644)
        args.export.chmod(0o755)
        raise SystemExit(0)
    with TemporaryDirectory() as work:
        result = run(Path(work))
    print(json.dumps({'registry': 'fixture only; not live approval', 'report_store': 'memory fixture',
                      'reports': [MessageToDict(r) for r in result]}, ensure_ascii=False, indent=2))
