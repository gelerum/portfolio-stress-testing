"""Nine-case live source audit and retrospective market-risk controls, separate from event scores."""

import argparse
import json
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta
from math import isclose, isfinite
from pathlib import Path
from statistics import median, quantiles
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener
from zoneinfo import ZoneInfo

import historical_audit as audit
import historical_run as runner
from fed_replay import run as fed
from historical_source_probe import discover

# Source aliases only, never proxy a continuous future for an exact expired contract.
CHART = {'svb-kre': ('KRE', 'USD'), 'red-sea-maersk': ('MAERSK-B.CO', 'DKK'),
         'deepseek-nvda': ('NVDA', 'USD'), 'china-rare-earth-mp': ('MP', 'USD'),
         'black-sea-wheat': ('ZWU23.CBT', 'USD')}
ALFRED = {'spot-etf-bitcoin': ('btc_history', 'CBBTCUSD', '2024-04-12',
           '67884ee883828a450db873bfddffe56574877f7167c9938eab24ce1dd6a005f6'),
          'boj-hike-usdjpy': ('boj_fx_history', 'DEXJPUS', '2024-08-20',
           '516b7af11cdc88a642692d94ff318079fb3229924e9bffdc778b0d712ba79d5b')}


def chart_url(symbol, first, last):
    start = datetime.combine(first, time(), UTC)
    exclusive_end = datetime.combine(last + timedelta(days=1), time(), UTC)
    args = {'period1': int(start.timestamp()), 'period2': int(exclusive_end.timestamp()),
            'interval': '1d', 'events': 'splits'}
    return f'https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe="")}?{urlencode(args)}'


def chart_marks(raw, symbol, currency, first, last):
    result, = json.loads(raw)['chart']['result']
    meta = result['meta']
    if (meta['symbol'], meta['currency'], meta['dataGranularity']) != (symbol, currency, '1d'):
        raise ValueError('price dataset identity mismatch')
    # Settlement cannot be inferred from a generic chart close for a futures contract.
    if symbol.endswith('.CBT') or meta.get('instrumentType') not in {'EQUITY', 'ETF'}:
        raise ValueError('provider did not prove the required price convention')
    zone = ZoneInfo(meta['exchangeTimezoneName'])
    splits = result.get('events', {}).get('splits', {})
    if splits:
        # Do not infer the adjustment convention: use only the post-split segment.
        first = max(first, max(datetime.fromtimestamp(row['date'], zone).date() for row in splits.values()))
    rows = {}
    for stamp, value in zip(result['timestamp'], result['indicators']['quote'][0]['close'], strict=True):
        day = datetime.fromtimestamp(stamp, zone).date()
        if day > last:
            raise ValueError('source returned observations after requested boundary')
        if day < first or value is None:
            continue
        if day in rows or not isfinite(value) or value <= 0:
            raise ValueError('invalid closing price')
        rows[day] = value
    return rows


def fetch_chart(symbol, currency, first, last):
    url = chart_url(symbol, first, last)
    request = Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with build_opener(runner.NoRedirect()).open(request, timeout=12) as result:
        raw = result.read(runner.MAX_INPUT_BYTES + 1)
    if len(raw) > runner.MAX_INPUT_BYTES:
        raise ValueError('provider response exceeds the budget')
    return chart_marks(raw, symbol, currency, first, last), {'url': url, 'sha256': fed.sha(raw),
              'status': 'retrospective_vendor_reconstruction', 'symbol': symbol, 'currency': currency}


def empirical_returns(prices, *, cutoff, anchor, days):
    if not prices or not max(prices) == anchor or anchor > cutoff or days < 1:
        raise ValueError('invalid cutoff or missing anchor')
    dates = sorted(prices)
    samples = []
    for end in dates:
        start = bisect_right(dates, end - timedelta(days=days)) - 1
        if start >= 0 and 0 <= (end - dates[start]).days - days <= 7:
            samples.append(prices[end] / prices[dates[start]] - 1)
    if len(samples) < 60:
        raise ValueError('too few rolling historical samples')
    bounds = quantiles(samples, n=10, method='inclusive')
    return {'lower': bounds[0], 'center': median(samples), 'upper': bounds[-1], 'count': len(samples)}


def nickel_data(first, last):
    prices, sources = {}, []
    for year in range(first.year, last.year + 1):
        url = f'{audit.WESTMETALL}&year={year}'
        raw = runner.fetch(url)
        if len(raw) > runner.MAX_INPUT_BYTES:
            raise ValueError('oversized nickel benchmark response')
        data = {date.fromisoformat(d): v for d, v in audit.nickel_marks(raw).items()}
        eligible = {d: v for d, v in data.items() if first <= d <= last and d.year == year}
        if not eligible or any(not isfinite(v) or v <= 0 for v in eligible.values()):
            raise ValueError(f'no valid LME Nickel Cash marks in requested segment of {year}')
        prices.update(eligible)
        sources.append({'url': url, 'sha256': fed.sha(raw), 'rows_in_window': len(eligible)})
    return prices, {'status': 'retrospective_vendor_reconstruction', 'series': 'LME Nickel Cash Settlement',
                    'source_unit': 'USD/t', 'sources': sources}


def training(case, first, cutoff):
    case_id = case['id']
    if case_id in CHART:
        symbol, currency = CHART[case_id]
        return fetch_chart(symbol, currency, first, cutoff)
    if case_id == 'indonesia-nickel-quota':
        return nickel_data(first, cutoff)
    key, series, _, _ = ALFRED[case_id]
    _, raw, evidence = runner.verified_row(key, 'live')
    spec = runner.PINS[key]
    return {date.fromisoformat(d): v for d, v in fed.alfred_rows(raw, series, spec[2], spec[3], spec[4]).items()}, evidence


def actual(case, anchor, end):
    case_id = case['id']
    if case_id in CHART:
        return fetch_chart(*CHART[case_id], anchor, end)
    if case_id == 'indonesia-nickel-quota':
        return nickel_data(anchor, end)
    _, series, vintage, pin = ALFRED[case_id]
    cutoff = case['as_of']
    url = audit.alfred_url(series, cutoff, end.isoformat(), vintage)
    raw = runner.fetch(url)
    if fed.sha(raw) != pin:
        raise ValueError('evaluation vintage digest mismatch')
    pinned = fed.alfred_rows(raw, series, vintage, cutoff, end.isoformat())
    evidence = {'url': url, 'sha256': pin, 'vintage': vintage}
    if anchor.isoformat() < cutoff:
        extra_url = audit.alfred_url(series, anchor.isoformat(), end.isoformat(), vintage)
        extra = runner.fetch(extra_url)
        rows = fed.alfred_rows(extra, series, vintage, anchor.isoformat(), end.isoformat())
        if any(rows.get(d) != value for d, value in pinned.items()):
            raise ValueError('extended evaluation vintage differs on pinned dates')
        pinned = rows
        evidence.update(extended_url=extra_url, extended_sha256=fed.sha(extra))
    return {date.fromisoformat(d): v for d, v in pinned.items()}, evidence


def control(case, end_date, work):
    case_id = case['id']
    if case_id not in CHART and case_id not in ALFRED and case_id != 'indonesia-nickel-quota':
        return {'state': 'no_exact_price_adapter'}
    cutoff = date.fromisoformat(case['as_of'])
    end = date.fromisoformat(end_date)
    first = cutoff - timedelta(days=4 * 365)
    try:
        prices, source = training(case, first, cutoff)
        anchor = max(prices)
        if (cutoff - anchor).days > 7:
            raise ValueError('stale cutoff mark')
        inferred = empirical_returns(prices, cutoff=cutoff, anchor=anchor, days=(end - anchor).days)
        mark = prices[anchor]
        branches = {}
        for name, shift in [('flat', 0), *[(key, inferred[key]) for key in ('lower', 'center', 'upper')]]:
            calc = audit.engine_path(case, mark, end.isoformat(), beta=1, shock=shift)
            if not isclose(calc['prices'][end.isoformat()], mark * (1 + shift)):
                raise ValueError('control Engine branch does not reconcile')
            branches[name] = calc['prices'][end.isoformat()]
        save = {'scope': 'market_risk_control_not_an_event_model', 'anchor_date': anchor.isoformat(),
                'anchor_price': mark, 'requested_cutoff': cutoff.isoformat(), 'end_date': end.isoformat(),
                'training_prices_sha256': fed.sha(fed.encoded({d.isoformat(): v for d, v in prices.items()})),
                'input_source': source, 'training_return_samples': inferred['count'], 'terminal_prices': branches}
        work.mkdir(parents=True, exist_ok=True)
        runner.journal(work / 'control-before-actual.json', save)
    except HTTPError as exc:
        return {'state': 'source_http_error', 'http_status': exc.code}
    except (ValueError, KeyError, TypeError, IndexError, OSError, URLError) as exc:
        return {'state': 'control_input_unavailable', 'reason': str(exc)[:180]}
    sealed = (work / 'control-before-actual.json').read_bytes()
    if json.loads(sealed) != save:
        raise ValueError('sealed control mismatch')
    try:
        realised, evidence = actual(case, anchor, end)
        if anchor not in realised or not isclose(realised[anchor], mark, rel_tol=1e-8) or end not in realised:
            raise ValueError('evaluation source does not confirm the same dated start and end')
        observed_end = realised[end]
        return {'state': 'retrospective_control_scored', **save, 'seal_sha256': fed.sha(sealed),
                'actual_source': evidence, 'observed_return_pct': 100 * (observed_end / mark - 1),
                'flat_error_pp': 100 * (mark - observed_end) / mark,
                'median_error_pp': 100 * (branches['center'] - observed_end) / mark,
                'inside_empirical_range': branches['lower'] <= observed_end <= branches['upper']}
    except (ValueError, KeyError, TypeError, IndexError, OSError, URLError) as exc:
        return {'state': 'control_sealed_without_comparable_actual', **save, 'seal_sha256': fed.sha(sealed),
                'reason': str(exc)[:180]}


def fx_sensitivity(case, end_date, work):
    """Rebuild the BoJ research model from live inputs; do not promote retrospective MOF data."""
    try:
        _, fx_raw, fx_source = runner.verified_row('boj_fx_history', 'live')
        _, us_raw, us_source = runner.verified_row('boj_us_yield', 'live')
        cutoff = case['as_of']
        fx = fed.alfred_rows(fx_raw, 'DEXJPUS', cutoff, '2018-01-01', cutoff)
        us = fed.alfred_rows(us_raw, 'DGS2', cutoff, '2018-01-01', cutoff)
        anchor = max(fx)
        with build_opener(runner.NoRedirect()).open(audit.MOF, timeout=12) as result:
            raw = result.read(4 * runner.MAX_INPUT_BYTES + 1)
        if len(raw) > 4 * runner.MAX_INPUT_BYTES:
            raise ValueError('MOF history is oversized')
        jp = audit.jgb(raw, anchor)
        fit = audit.fit_fx(fx, us, jp)
        ratio = -.0025  # Conditional 25 bp narrowing, not a measured BoJ surprise.
        paths = {name: audit.engine_path(case, fx[anchor], end_date, beta=fit['beta'], shock=shock)
                 for name, shock in [('base', 0), ('conditional', ratio)]}
        end_prices = {name: path['prices'][end_date] for name, path in paths.items()}
        saved = {'status': 'research_event_sensitivity_not_admitted', 'anchor_date': anchor,
                 'anchor_value': fx[anchor], 'end_date': end_date, 'spread_shock_bp': -25, 'fit': fit,
                 'mof_url': audit.MOF, 'mof_sha256': fed.sha(raw), 'mof_last_used': max(jp),
                 'fx_source': fx_source, 'us_yield_source': us_source, 'end_prices': end_prices,
                 'blocker': 'retrospective MOF archive does not prove exact historical release vintage; shock is illustrative'}
        work.mkdir(parents=True, exist_ok=True)
        path = work / 'fx-research-before-actual.json'
        runner.journal(path, saved)
        seal = fed.sha(path.read_bytes())
        realised, evidence = actual(case, date.fromisoformat(anchor), date.fromisoformat(end_date))
        if realised.get(date.fromisoformat(anchor)) != fx[anchor]:
            raise ValueError('evaluation does not confirm the fallback anchor')
        value = realised[date.fromisoformat(end_date)]
        return {**saved, 'evaluation_source': evidence, 'seal_sha256': seal,
                'actual_price': value, 'signed_error_pp': {n: 100 * (p - value) / fx[anchor] for n, p in end_prices.items()}}
    except (ValueError, KeyError, TypeError, IndexError, OSError, URLError) as exc:
        return {'status': 'research_candidate_blocked', 'reason': str(exc)[:180]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--qualification', choices=('fresh', 'archived'), default='fresh')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    cases = json.loads(runner.CORPUS.read_bytes())
    windows = {cid: entry['prices'][-1][0] for cid, entry in
               json.loads(runner.CORPUS.with_name('observations.json').read_bytes()).items()}
    with ThreadPoolExecutor(5) as pool:
        pending = pool.submit(discover)
        boj = next(case for case in cases if case['id'] == 'boj-hike-usdjpy')
        fx = pool.submit(fx_sensitivity, boj, windows[boj['id']], args.output / boj['id'])
        controls = [pool.submit(control, case, windows[case['id']], args.output / case['id']) for case in cases]
        fed_case = next(case for case in cases if case['id'] == fed.CASE_ID)
        work = args.output / fed.CASE_ID
        work.mkdir(exist_ok=True)
        event = runner.prepare(work, runner.case_plan(fed_case), 'live', args.qualification)
        event_score = runner.score(work, event, 'live')
        discovery = pending.result()
        rows = []
        for case, result in zip(cases, controls, strict=True):
            cid = case['id']
            rows.append({'plan': runner.case_plan(case), 'discovery': discovery[cid], 'control': result.result(),
                         'event_status': event['state'] if cid == fed.CASE_ID else 'no_validated_event_model',
                         'event_run_id': event['run_id'] if cid == fed.CASE_ID else None,
                         'event_score': event_score if cid == fed.CASE_ID else None,
                         'research_event_candidate': fx.result() if cid == boj['id'] else None})
    runner.journal(args.output / 'nine-cases.json', rows)
    for row in rows:
        print(row['plan']['id'], row['event_status'], row['control']['state'])
    return int(event['state'] != 'sealed')


if __name__ == '__main__':
    raise SystemExit(main())
