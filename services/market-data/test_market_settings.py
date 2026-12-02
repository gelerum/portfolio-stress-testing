import os
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import market_settings
from loaders import _load_tinvest


class MarketSettingsTests(unittest.TestCase):
    def test_tinvest_ca_is_scoped_and_takes_priority(self):
        day = date(2026, 11, 27)
        with (patch("loaders.market_settings", return_value={"T_INVEST_TOKEN": "test",
                "T_INVEST_CA_BUNDLE": "/certs/invest.pem", "REQUESTS_CA_BUNDLE": "/certs/global.pem"}),
              patch("loaders._invest_call", return_value={"candles": []}) as invest):
            self.assertEqual(list(_load_tinvest({"ticker": "LKOH", "class_code": "TQBR"}, day, day)), [])
        self.assertEqual(invest.call_args.args[2], "/certs/invest.pem")

    def test_reads_only_root_dotenv_and_prioritizes_environment(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        service = root / "services" / "market-data"
        service.mkdir(parents=True)
        (root / "compose.yaml").touch()
        (root / ".env").write_text("FRED_API_KEY=root-value\nT_INVEST_TOKEN=root-token\n")
        (service / ".env").write_text("FRED_API_KEY=wrong\nSERVICE_ONLY=wrong\n")
        with (patch.object(market_settings, "__file__", str(service / "market_settings.py")),
              patch.dict(os.environ, {"T_INVEST_TOKEN": "process-token"}, clear=True)):
            self.assertEqual(market_settings.market_settings(), {
                "FRED_API_KEY": "root-value", "T_INVEST_TOKEN": "process-token",
            })
