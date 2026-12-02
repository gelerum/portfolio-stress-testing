"""SMLT / P13 calendar pilot. Fetch explicitly, then replay without network."""

import argparse
import bisect
import hashlib
import json
import math
import ssl
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import median
from urllib.parse import urlencode
from urllib.request import urlopen

START, END = '2025-01-01', '2026-11-27'
ISIN = 'RU000A107RZ0'
ISS = 'https://iss.moex.com/iss/'
HISTORY = {
    'share': 'shares/boards/TQBR/securities/SMLT',
    'bond': f'bonds/boards/TQCB/securities/{ISIN}',
    'market': 'index/securities/IMOEX',
    'sector': 'index/securities/MOEXRE',
}


def records(response, name):
    table = response[name]
    return [dict(zip(table['columns'], row, strict=True)) for row in table['data']]


def capture(cafile):
    context = ssl.create_default_context(cafile=cafile)
    sources = []

    def fetch(path, **params):
        url = ISS + path + '?' + urlencode({'iss.meta': 'off', **params})
        with urlopen(url, context=context, timeout=15) as response:
            raw = response.read(2_000_001)
            if response.url != url or len(raw) > 2_000_000:
                raise ValueError('unexpected ISS response')
        sources.append({'url': url, 'sha256': hashlib.sha256(raw).hexdigest()})
        return json.loads(raw)

    def pages(path, name, **params):
        rows = []
        for _ in range(40):
            page = fetch(path, start=len(rows), **params)
            cursor, = records(page, f'{name}.cursor')
            part = records(page, name)
            if cursor['INDEX'] != len(rows) or not part or len(rows) + len(part) > cursor['TOTAL']:
                raise ValueError(f'invalid cursor: {path}')
            rows.extend(part)
            if len(rows) == cursor['TOTAL']:
                return rows
        raise ValueError(f'too many pages: {path}')

    series = {}
    for key, path in HISTORY.items():
        rows = pages('history/engines/stock/markets/' + path + '.json', 'history', **{'from': START, 'till': END})
        wanted = ('TRADEDATE', 'CLOSE', 'NUMTRADES', 'ZSPREAD', 'ACCINT', 'FACEVALUE')
        series[key] = [{col: row[col] for col in wanted if col in row} for row in rows]
    coupons = pages(f'statistics/engines/stock/markets/bonds/bondization/{ISIN}.json', 'coupons')
    dates = sorted({row['coupondate'] for row in coupons if row['isin'] == ISIN and START <= row['coupondate'] <= END})
    return {'start': START, 'end': END, 'captured_at': datetime.now(UTC).isoformat(),
            'sources': sources, 'series': series, 'scheduled_dates': dates,
            'paid_disclosure': [], 'late_disclosure': []}


def marks(rows, traded):
    out, seen = {}, set()
    for row in rows:
        day = row['TRADEDATE']
        if day in seen:
            raise ValueError(f'duplicate close {day}')
        seen.add(day)
        close = row['CLOSE']
        if close is not None and math.isfinite(close) and close > 0 and (not traded or row['NUMTRADES'] > 0):
            out[day] = row
    return out


def summary(values):
    count = len(values)
    if not count:
        return {'n': 0}
    positive = sum(v > 0 for v in values)
    p = positive / count
    z = 1.959963984540054
    center = (p + z * z / (2 * count)) / (1 + z * z / count)
    radius = z * math.sqrt(p * (1 - p) / count + z * z / (4 * count**2)) / (1 + z * z / count)
    return {'n': count, 'positive': positive, 'zero': sum(v == 0 for v in values),
            'median': median(values), 'wilson_95_positive': [center - radius, center + radius]}


def study(data):
    if data['paid_disclosure'] or data['late_disclosure']:
        raise ValueError('this pilot does not score disclosures without timestamp-to-session validation')
    series = {key: marks(rows, key in ('share', 'bond')) for key, rows in data['series'].items()}
    days = sorted(set.intersection(*(set(xs) for xs in series.values())))
    if len(days) < 2:
        raise ValueError('not enough common closes')

    def move(left, right):
        ret = {key: (rows[right]['CLOSE'] / rows[left]['CLOSE'] - 1) * 100 for key, rows in series.items()}
        b0, b1 = series['bond'][left], series['bond'][right]
        spread = (b0['ZSPREAD'], b1['ZSPREAD'])
        return {'share_pct': ret['share'], 'ex_market_pp': ret['share'] - ret['market'],
                'ex_sector_pp': ret['share'] - ret['sector'], 'bond_clean_return_pct': ret['bond'],
                'zspread_change': spread[1] - spread[0] if all(x is not None and math.isfinite(x) for x in spread) else None}

    events, blocked, seen = [], set(), set()
    for scheduled in data['scheduled_dates']:
        i = bisect.bisect_left(days, scheduled)
        if i in seen:
            raise ValueError('multiple dates map to one session; deduplicate before scoring')
        seen.add(i)
        blocked.update(range(i - 1, i + 2))
        row = {'scheduled': scheduled, 't0': days[i] if i < len(days) else None}
        if 0 < i < len(days):
            row['shift_calendar_days'] = (date.fromisoformat(days[i]) - date.fromisoformat(scheduled)).days
            row['one_session'] = move(days[i - 1], days[i])
            if i + 1 < len(days):
                row['two_sessions'] = move(days[i - 1], days[i + 1])
        events.append(row)

    output = {}
    for name, increment in (('one_session', 0), ('two_sessions', 1)):
        calendar = [row[name] for row in events if name in row]
        controls = [move(days[i - 1], days[i + increment]) for i in range(1, len(days) - increment)
                    if not set(range(i, i + increment + 1)) & blocked]
        metrics = ('share_pct', 'ex_market_pp', 'ex_sector_pp', 'bond_clean_return_pct', 'zspread_change')
        output[name] = {}
        for label, rows in (('calendar', calendar), ('controls', controls)):
            spreads = [r for r in rows if r['zspread_change'] is not None and r['zspread_change'] != 0 and r['ex_sector_pp'] != 0]
            output[name][label] = {key: summary([r[key] for r in rows if r[key] is not None]) for key in metrics}
            output[name][label]['sector_adjusted_stock_credit_direction'] = {
                'n': len(spreads), 'same_direction': sum(r['ex_sector_pp'] * r['zspread_change'] < 0 for r in spreads)}
    return {'raw_rows': {key: len(rows) for key, rows in data['series'].items()},
            'valid_rows': {key: len(rows) for key, rows in series.items()}, 'common_sessions': len(days),
            'first_common': days[0], 'last_common': days[-1], 'events': events, 'summary': output}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inputs', type=Path)
    parser.add_argument('results', type=Path)
    parser.add_argument('--fetch', action='store_true')
    parser.add_argument('--ca-file')
    args = parser.parse_args()
    if args.fetch:
        data = capture(args.ca_file)
        args.inputs.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n')
    data = json.loads(args.inputs.read_bytes())
    results = study(data)
    results['inputs_sha256'] = hashlib.sha256(args.inputs.read_bytes()).hexdigest()
    args.results.write_text(json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False) + '\n')


if __name__ == '__main__':
    main()
