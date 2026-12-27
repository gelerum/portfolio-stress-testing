"""Bounded public source discovery for the historical corpus; results are candidates, not inputs."""

import json
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from subprocess import TimeoutExpired, run
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener
from xml.etree import ElementTree

from historical_run import NoRedirect

ROOT = Path(__file__).resolve().parents[1]
# These are discovery tasks and candidate catalogs, not claims about individual observations.
TASKS = {
    'fed-hike-nasdaq100': ('FRED NASDAQ100 March 2022 DGS2 vintage', 'Federal Reserve FOMC monetary policy surprise 2022 futures',
                           ('https://fred.stlouisfed.org/series/NASDAQ100', 'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm')),
    'svb-kre': ('State Street KRE historical NAV March 2023 close', 'FDIC SVB deposits March 2023 bank funding H8',
                ('https://www.fdic.gov/resources/resolutions/bank-failures/failed-bank-list/silicon-valley.html',
                 'https://www.federalreserve.gov/releases/h8/')),
    'black-sea-wheat': ('CME CBOT September 2023 wheat ZWU23 settlement July August', 'UN Black Sea Grain Initiative vessel movements historical July 2023',
                       ('https://www.cmegroup.com/markets/agriculture/grains/wheat.settlements.html',
                        'https://www.un.org/en/black-sea-grain-initiative/data')),
    'red-sea-maersk': ('Nasdaq Copenhagen MAERSK B historical December 2023', 'Maersk Red Sea December 2023 shipping freight fuel rerouting',
                      ('https://www.nasdaq.com/european-market-activity/shares/maersk-b', 'https://www.maersk.com/news')),
    'spot-etf-bitcoin': ('FRED Coinbase CBBTCUSD January 2024 vintage', 'SEC spot bitcoin ETF January 2024 anticipated net inflows forecast',
                         ('https://fred.stlouisfed.org/series/CBBTCUSD', 'https://www.sec.gov/files/rules/sro/nysearca/2024/34-99306.pdf')),
    'boj-hike-usdjpy': ('FRED DEXJPUS 2024 July 30 ALFRED vintage', 'Japan MOF two year JGB yield July 2024 release daily vintage',
                       ('https://fred.stlouisfed.org/series/DEXJPUS',
                        'https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/historical/jgbcme_all.csv')),
    'deepseek-nvda': ('Nasdaq NVDA split adjusted historical January 2025', 'NVIDIA filings DeepSeek compute demand January 2025',
                     ('https://www.nasdaq.com/market-activity/stocks/nvda/historical', 'https://data.sec.gov/submissions/CIK0001045810.json')),
    'china-rare-earth-mp': ('NYSE MP Materials historical price April 2025 July 2025', 'USGS MOFCOM rare earth export April 2025 MP Materials product exposure',
                           ('https://data.sec.gov/submissions/CIK0001801368.json', 'https://www.usgs.gov/centers/national-minerals-information-center/rare-earths-statistics-and-information')),
    'indonesia-nickel-quota': ('Westmetall LME Nickel Cash Settlement February May 2026', 'Indonesia ESDM RKAB 2026 nickel ore quota production official',
                              ('https://www.westmetall.com/en/markdaten.php?action=table&field=LME_Ni_cash', 'https://www.esdm.go.id/en')),
}
HOSTS = frozenset(urlsplit(url).hostname for _, _, urls in TASKS.values() for url in urls) | {
    'alfred.stlouisfed.org', 'www.boj.or.jp', 'www.sec.gov', 'www.nasdaq.com', 'www.nasdaqomxnordic.com',
    'www.federalreserve.gov', 'www.mof.go.jp', 'english.mofcom.gov.cn', 'www.chicagofed.org',
}

# Runs inside the existing Market Data image. Credentials remain inside the container.
WORKER = '''
import json, os, sys
from web_discovery import searxng_config, searxng_links
jobs = json.load(sys.stdin)
try:
    endpoint, headers = searxng_config(os.getenv('SEARXNG_URL'), os.getenv('SEARXNG_API_KEY'),
                                      os.getenv('SEARXNG_AUTH', 'x-api-key'))
except (ValueError, TypeError) as exc:
    for key in jobs: print(json.dumps([key, [], str(exc)]), flush=True)
else:
    from concurrent.futures import ThreadPoolExecutor
    def lookup(item):
        key, query = item
        try:
            return key, sorted(searxng_links(query, endpoint, headers))[:40], None
        except (ValueError, TypeError) as exc:
            return key, [], str(exc)
    with ThreadPoolExecutor(4) as pool:
        for row in pool.map(lookup, jobs.items()): print(json.dumps(row), flush=True)
'''


def search(tasks):
    try:
        result = run(['docker', 'compose', 'exec', '-T', 'market-data-rpc', '.venv/bin/python', '-c', WORKER],
                     cwd=ROOT, input=json.dumps(tasks), text=True, capture_output=True, timeout=100, check=False)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        if result.returncode or any(not isinstance(row, list) or len(row) != 3 for row in rows):
            return {}
        return {key: {'links': links, 'error': error} for key, links, error in rows if key in tasks}
    except (TimeoutExpired, OSError, ValueError, TypeError):
        return {}


def public_search(query):
    # Only the versioned public corpus queries reach this fallback, never user text or credentials.
    if query not in {q for price, mechanism, _ in TASKS.values() for q in (price, mechanism)}:
        raise ValueError('query is not a public corpus task')
    url = f'https://www.bing.com/search?{urlencode({"format": "rss", "q": query})}'
    try:
        request = Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with build_opener(NoRedirect()).open(request, timeout=8) as response:
            raw = response.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024 or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
            raise ValueError('invalid RSS payload')
        doc = ElementTree.fromstring(raw)
        if doc.tag != 'rss':
            raise ValueError('expected RSS')
        return {'links': [node.text for node in doc.findall('./channel/item/link') if node.text][:40], 'error': None}
    except (OSError, ValueError, ElementTree.ParseError) as exc:
        return {'links': [], 'error': type(exc).__name__}


def approved_url(url):
    try:
        parts = urlsplit(url)
        return (url.isascii() and len(url) <= 1024 and parts.scheme == 'https' and parts.hostname in HOSTS
                and parts.netloc.lower() == parts.hostname and not parts.fragment and parts.username is None
                and not any(ch.isspace() or ord(ch) < 32 for ch in url))
    except (ValueError, TypeError, AttributeError):
        return False


def inspect_candidate(url):
    if not approved_url(url):
        raise ValueError('unapproved candidate')
    try:
        request = Request(url, headers={'User-Agent': 't-simulation research contact: market-data documentation'})
        with build_opener(NoRedirect()).open(request, timeout=8) as response:
            prefix = response.read(64 * 1024)
            return {'url': url, 'https_status': response.status, 'prefix_bytes': len(prefix),
                    'prefix_sha256': sha256(prefix).hexdigest(), 'status': 'unverified_candidate'}
    except HTTPError as exc:
        return {'url': url, 'https_status': exc.code, 'status': 'not_retrieved'}
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        return {'url': url, 'error': type(exc).__name__, 'status': 'not_retrieved'}


def discover(*, searcher=search, fallback=public_search, inspector=inspect_candidate):
    queries = {f'{case}:{role}': query for case, (price, mechanism, _) in TASKS.items()
               for role, query in [('price', price), ('mechanism', mechanism)]}
    answers = searcher(queries)
    need_fallback = [key for key in queries if not answers.get(key, {}).get('links')]
    with ThreadPoolExecutor(5) as pool:
        fallback_answers = dict(zip(need_fallback, pool.map(fallback, [queries[key] for key in need_fallback]), strict=True))
    plans = {}
    for case, (_, _, seed) in TASKS.items():
        attempts = []
        for role in ('price', 'mechanism'):
            key = f'{case}:{role}'
            answer = answers.get(key, {'links': [], 'error': 'search_worker_unavailable'})
            rescued = fallback_answers.get(key)
            received = (rescued or answer)['links']
            links = sorted({url for url in received if approved_url(url) and not urlsplit(url).query})[:2]
            attempts.append({'role': role, 'query': queries[key], 'searxng_error': answer['error'],
                             'provider': 'bing_rss' if rescued is not None else 'searxng',
                             'search_error': (rescued or answer)['error'], 'search_result_count': len(received),
                             'allowlisted_candidates': links})
        urls = list(dict.fromkeys([*seed, *(link for item in attempts for link in item['allowlisted_candidates'])]))
        plans[case] = (attempts, urls)
    all_urls = sorted({url for _, urls in plans.values() for url in urls})
    with ThreadPoolExecutor(8) as pool:
        pages = dict(zip(all_urls, pool.map(inspector, all_urls), strict=True))
    return {case: {'search_attempts': attempts, 'source_attempts': [pages[url] for url in urls],
                   'interpretation': 'candidates only; no automatic event-model or PIT proof'}
            for case, (attempts, urls) in plans.items()}
