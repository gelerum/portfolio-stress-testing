"""Run inside the pilot Gateway with its own tokens; never approves modules."""

import argparse
import hashlib
import json
import math
import os
import sys
from pathlib import Path

import grpc
from gateway import ScenarioClient

EXPECTED = {'issuer-credit-yield': (-103.512843, 0), 'issuer-credit-joint': (-103.512843, -2969),
            'issuer-credit-default': (-19127.5, -7422.5)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('run', 'read-back'))
    args = parser.parse_args()
    root = Path('/issuer-credit')
    catalog = json.loads((root / 'catalog.json').read_bytes())
    digest = hashlib.sha256((root / 'portfolio.json').read_bytes()).digest()
    scenarios = [item['id'] for item in catalog['candidates']]
    if len(scenarios) != 3 or set(scenarios) != EXPECTED.keys():
        raise ValueError('unexpected release catalog')
    with (grpc.insecure_channel(os.environ['SCENARIO_AGENT_TARGET']) as agent,
          grpc.insecure_channel(os.environ['SIMULATION_GATEWAY_TARGET']) as runner):
        client = ScenarioClient(agent, os.environ['SCENARIO_AGENT_GATEWAY_TOKEN'], runner_channel=runner,
                                runner_token=os.environ['SIMULATION_GATEWAY_TOKEN'])
        if args.stage == 'run':
            results = [client.run(name, catalog['portfolioSnapshotId'], digest) for name in scenarios]
            snapshots = set()
            for name, result in zip(scenarios, results, strict=True):
                positions = {item['ticker']: item['deltaRub'] for item in result['positions']}
                actual = [positions[ticker] for ticker in ('RU000A107RZ0', 'SMLT')]
                coverage = result['coverage']
                if (not all(math.isclose(x, y, abs_tol=.01) for x, y in zip(actual, EXPECTED[name], strict=True))
                        or coverage != {'modeledPositions': 2, 'totalPositions': 2, 'comparisonDates': 1}
                        or not math.isclose(result['end']['baseRub'], 68817.5, abs_tol=.01)
                        or not math.isclose(result['end']['deltaRub'], sum(EXPECTED[name]), abs_tol=.01)
                        or not result.get('reportReceipt')):
                    raise ValueError('release report does not match expected coverage or shock')
                snapshots.add(result['passport']['snapshotSha256'])
            if len(snapshots) != 1 or not next(iter(snapshots)):
                raise ValueError('release reports used different Market Data snapshots')
            print(json.dumps(results, ensure_ascii=False))  # Keep private; contains report receipts.
        else:
            results = json.load(sys.stdin)
            if [r['scenarioId'] for r in results] != scenarios:
                raise ValueError('release evidence does not match catalog')
            for result in results:
                receipt = result.pop('reportReceipt')
                if client.saved(result['runId'], digest, receipt) != result:
                    raise ValueError('saved report changed after restart')
            for item in catalog['candidates']:
                item.pop('pendingApproval', None)
                item['available'] = True
            print(json.dumps(catalog, ensure_ascii=False))


if __name__ == '__main__':
    from gateway import AgentRejected, AgentUnavailable

    try:
        main()
    except (AgentRejected, AgentUnavailable) as error:
        raise SystemExit(f'release check failed: {getattr(error, "code", "unavailable")}') from None
