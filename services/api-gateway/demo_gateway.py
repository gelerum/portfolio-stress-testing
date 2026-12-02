"""Local demo HTTP gateway; runs the existing offline simulator in process."""
import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from tsim2.calendar import WeekdayCalendar
from tsim2.data import Snapshot
from tsim2.engine import simulate
from tsim2.scenario import loads, parse

core_dir = os.environ.get('SIM_CORE_DIR')
CORE = Path(core_dir) if core_dir else Path(__file__).resolve().parents[2] / 'legacy/research_v2/core'
SCENARIO = parse(loads((CORE / 'scenarios/hormuz_mvp.json').read_text(encoding='utf-8')))
SNAPSHOT = Path(os.environ.get('SIM_SNAPSHOT_DIR', CORE / 'snapshots/2026-11-20'))
PORTFOLIO_ID = 'demo-hormuz-v1'
SCENARIO_ID = 'hormuz-closure'
TITLE = 'Полное перекрытие Ормузского пролива'


def scenarios(available):
    return {
        'portfolioSnapshotId': PORTFOLIO_ID,
        'portfolioLabel': 'Демонстрационный портфель',
        'positionCount': len(SCENARIO.positions),
        'valuationDate': SCENARIO.start.isoformat(),
        'customScenarioSupported': False,
        'candidates': [{
            'id': SCENARIO_ID, 'title': TITLE, 'available': available,
            'reason': 'Модель убирает поставки нефти через пролив без дополнительной компенсации и оценивает реакцию бумаг на изменение цены нефти.',
            'endDate': SCENARIO.end.isoformat(),
        }],
    }


def report(result):
    base = {row['date']: row for row in result.traces['base']}
    stress = {row['date']: row for row in result.traces['stress']}
    dates = sorted(base.keys() & stress.keys())
    if not dates:
        raise ValueError('No comparable valuations')
    series = []
    for day in dates:
        b, s = base[day]['portfolio_rub'], stress[day]['portfolio_rub']
        delta = s - b
        series.append({'date': day.isoformat(), 'baseRub': b, 'stressRub': s,
                       'deltaRub': delta, 'deltaPct': 100 * delta / b if b > 0 else None})
    worst_index = min(range(len(dates)), key=lambda i: series[i]['deltaRub'])
    worst = series[worst_index] if series[worst_index]['deltaRub'] < 0 else None
    day = dates[worst_index] if worst else dates[-1]
    values = {row['ticker']: row['value_rub'] for row in base[day]['position_valuations']}
    positions = [{'ticker': row['ticker'], 'deltaRub': row['value_rub'] - values[row['ticker']]}
                 for row in stress[day]['position_valuations']]
    positions.sort(key=lambda row: (-abs(row['deltaRub']), row['ticker']))
    return {
        'scenarioId': SCENARIO_ID, 'title': TITLE, 'currency': 'RUB',
        'startDate': dates[0].isoformat(), 'endDate': dates[-1].isoformat(),
        'series': series, 'end': series[-1], 'worst': worst,
        'contributionDate': day.isoformat(), 'positions': positions,
        'coverage': {'modeledPositions': len(positions), 'totalPositions': len(result.scenario.positions),
                     'comparisonDates': len(dates)},
        'source': 'Фиксированный офлайн-снимок рыночных и отраслевых рядов; позиции демонстрационные.',
        'limitations': [
            'В стрессовой ветке пролив полностью перекрыт; дополнительная компенсация поставок не моделируется.',
            'Реакция бумаг на нефтяной шок оценивается по историческим данным; прочие факторы не моделируются.',
            'Модель пересчитывает стоимость по будням, без точного биржевого календаря.',
        ],
    }


class Gateway(BaseHTTPRequestHandler):
    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def error(self, status, code):
        self.send_json(status, {'code': code})

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/api/v1/portfolio':
            return self.error(404, 'portfolio_unsupported')
        if path != '/api/v1/scenarios':
            return self.error(404, 'not_found')
        try:
            Snapshot.load(SNAPSHOT)
            available = True
        except (OSError, ValueError, LookupError):
            available = False
        self.send_json(200, scenarios(available))

    def do_POST(self):
        if urlsplit(self.path).path != '/api/v1/runs':
            return self.error(404, 'not_found')
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 8192 or self.headers.get_content_type() != 'application/json':
                raise ValueError('Invalid body')
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict) or set(body) not in (
                {'portfolioSnapshotId', 'scenarioId'}, {'portfolioSnapshotId', 'description'},
            ) or not all(isinstance(v, str) and v.strip() for v in body.values()):
                raise ValueError('Invalid request')
        except (ValueError, OSError):
            return self.error(400, 'invalid_request')
        if body['portfolioSnapshotId'] != PORTFOLIO_ID:
            return self.error(409, 'unknown_portfolio')
        if body.get('scenarioId') != SCENARIO_ID:
            return self.error(422, 'unsupported_scenario')
        try:
            snapshot = Snapshot.load(SNAPSHOT)
            result = simulate(SCENARIO, snapshot, WeekdayCalendar())
        except (OSError, ValueError, LookupError):
            logging.exception('Demo inputs unavailable')
            return self.error(503, 'data_unavailable')
        try:
            output = report(result)
            json.dumps(output, allow_nan=False)
        except (ValueError, LookupError, ArithmeticError):
            logging.exception('Invalid simulator result')
            return self.error(500, 'calculation_failed')
        self.send_json(200, output)


if __name__ == '__main__':
    address = os.environ.get('GATEWAY_HOST', '127.0.0.1')
    port = int(os.environ.get('GATEWAY_PORT', '8000'))
    ThreadingHTTPServer((address, port), Gateway).serve_forever()
