#!/usr/bin/env python3
"""Probe current product routing, not forecast accuracy at a historical cutoff."""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from probe_geopolitical_scenarios import SCOPES, digest, run

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / 'services/review-agent/historical/v1/scenarios.json'


def hypothesis(case):
    return (f"Исторический сценарий. Представь, что сейчас {case['as_of']}, до события. "
            f"Гипотеза на {case['event_date']}: {case['event']}. {case['shock']} "
            f"Оцени изменение цены {case['instrument']} от исходной цены в {case['unit']} "
            f"за горизонт {case['horizon']} (M — месяцы, D — дни). "
            "Для расчёта используй только сведения, доступные к указанной дате оценки. "
            "Не подставляй фактическое движение цены после события. "
            "Если численная оценка невозможна, назови конкретное недостающее звено.")


def readback(saved, run_id, number, text):
    if (saved.get('runId') != run_id or saved.get('scenarioId') != f'custom-{run_id}'
            or saved.get('passport', {}).get('selectionReason') != text):
        raise ValueError(f'wrong report identity or input for case {number}')
    # Deliberately omit credentials, receipts, and unrelated response fields.
    fields = (*SCOPES, 'runId', 'scenarioId', 'coverage', 'series', 'positions', 'passport', 'limitations', 'currency')
    return {name: saved[name] for name in fields if name in saved}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--max-wait', type=int, default=540)
    args = parser.parse_args()
    cases = json.loads(CASES.read_text(encoding='utf-8'))
    by_number = {case['document_number']: case for case in cases}
    result = run(args.base_url, [(case['document_number'], hypothesis(case)) for case in cases],
                 max_wait=args.max_wait, check_report=readback)
    result.update(probedAt=datetime.now(timezone.utc).isoformat(), mode='current_product_routing_only',
                  corpusSha256=digest(cases))
    for row in result['runs']:
        case = by_number[row['number']]
        row.update(caseId=case['id'], target=case['instrument'], requestedAsOf=case['as_of'],
                   requestedHorizon=case['horizon'])
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    for row in result['runs']:
        print(row['caseId'], row['state'], row.get('code', ''), row.get('detail', ''))
    return int(any(row['state'] in {'timeout', 'not_started', 'submit_error'} or row.get('report_error')
                   for row in result['runs']))


if __name__ == '__main__':
    raise SystemExit(main())
