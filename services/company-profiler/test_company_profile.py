import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from company_profile import read_profiles


class CompanyProfileTests(unittest.TestCase):
    def test_selects_latest_known_version_for_exact_instrument(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "profiles.json"
        old = {"instrument_uid": "lkoh-uid", "ticker": "LKOH", "version": 1,
               "available_at": "2026-02-01T10:00:00+00:00", "source_url": "https://example.test/issuer",
               "factors": {"oil": "Контекст нефтедобычи"}}
        new = {**old, "version": 2, "available_at": "2026-03-01T10:00:00+00:00"}
        wrong_ticker = {**old, "version": 3, "ticker": "T"}
        path.write_text(json.dumps({"schema_version": 1, "profiles": [new, wrong_ticker, old]}))
        portfolio = [{"instrument_uid": "lkoh-uid", "ticker": "LKOH", "instrument_type": "share"},
                     {"instrument_uid": "unrelated", "ticker": "LKOH", "instrument_type": "share"}]
        cutoff = "2026-02-26T00:00:00+00:00"
        self.assertEqual(read_profiles(path, portfolio, cutoff), {"lkoh-uid": old})
