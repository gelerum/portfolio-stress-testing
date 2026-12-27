import json
import unittest
from pathlib import Path

from scripts.check_release_evidence import check_brent, check_geopolitical

ROOT = Path(__file__).resolve().parents[1]
BRENT = ROOT / 'docs/research/artifacts/rebalance-acceptance'


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


class ReleaseEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.geo = load(ROOT / 'docs/stage-3/artifacts/geopolitical-ngrok-accepted-20261204.json')
        self.browser = load(BRENT / 'browser-report.json')
        self.readback = load(BRENT / 'readback.json')

    def test_archived_evidence_and_untrusted_summary(self):
        self.geo['acceptance'] = {}
        check_geopolitical(self.geo)
        check_brent(self.browser, self.readback)

    def test_current_browser_evidence_requires_same_pinned_passport(self):
        path = BRENT / 'iteration-10'
        browser = load(path / '1-browser.json')
        evidence = load(path / '1-readback.json')
        check_brent(browser, evidence)
        evidence['report']['passport']['marketCutoff'] = '2026-11-30'
        with self.assertRaisesRegex(ValueError, 'passport changed'):
            check_brent(browser, evidence)
        del browser['passport']
        with self.assertRaisesRegex(ValueError, 'missing its passport'):
            check_brent(browser, evidence)

    def test_duplicate_scenario_does_not_pass_on_count(self):
        self.geo['runs'][0] = self.geo['runs'][1]
        with self.assertRaisesRegex(ValueError, 'exactly one row'):
            check_geopolitical(self.geo)

    def test_disagreeing_identity(self):
        self.geo['runs'][0]['report']['runId'] = 'another-run'
        with self.assertRaisesRegex(ValueError, 'scenario #1'):
            check_geopolitical(self.geo)

    def test_wrong_denominator_and_ruble_scope(self):
        self.geo['runs'][7]['report']['cohortSensitivity']['denominator'] = 'Грузы, не таможенная стоимость'
        with self.assertRaisesRegex(ValueError, 'scenario #8'):
            check_geopolitical(self.geo)
        self.geo['runs'][5]['report']['currency'] = 'RUB'
        with self.assertRaisesRegex(ValueError, 'scenario #6'):
            check_geopolitical(self.geo)

    def test_changed_module_or_snapshot(self):
        for field in ('refs', 'snapshot'):
            with self.subTest(field=field):
                evidence = load(BRENT / 'readback.json')
                if field == 'refs':
                    evidence['refs'][0][2] = 'a' * 64
                else:
                    evidence[field] = 'a' * 64
                with self.assertRaisesRegex(ValueError, 'snapshot or admitted module'):
                    check_brent(self.browser, evidence)

    def test_changed_trade_on_readback(self):
        self.readback['report']['decision']['execution']['positions'][0]['shares'] += 1
        with self.assertRaisesRegex(ValueError, 'execution'):
            check_brent(self.browser, self.readback)


if __name__ == '__main__':
    unittest.main()
