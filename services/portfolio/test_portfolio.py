import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import grpc
from portfolio_client import PortfolioClient
from portfolio_rpc import create_server
from portfolio_snapshot import parse_portfolio
from tinvest_snapshot import build_snapshot, publish


class PortfolioTests(TestCase):
    def test_default_compose_snapshot_is_valid_and_explicitly_synthetic(self):
        path = Path(__file__).resolve().parents[1] / "scenario-discovery/examples/portfolio.json"
        raw = path.read_bytes()
        parse_portfolio(raw)
        self.assertIs(json.loads(raw)["synthetic_holdings"], True)

    def test_broker_mapping_and_rpc_preserve_published_bytes(self):
        def broker(method, payload, token):
            if method == "OperationsService/GetPortfolio":
                self.assertEqual(payload, {"accountId": "fixture", "currency": "RUB"})
                return {"positions": [{"instrumentType": "currency"}, {"instrumentType": "share",
                    "instrumentUid": "id", "quantity": {"units": "2", "nano": 500000000},
                    "currentPrice": {"currency": "rub", "units": "15"}}]}
            self.assertEqual(method, "InstrumentsService/ShareBy")
            self.assertEqual(payload["id"], "id")
            return {"instrument": {"uid": "id", "ticker": "LKOH", "currency": "rub"}}

        raw = build_snapshot("fixture", "fake", request=broker)
        self.assertEqual(float(json.loads(raw)["total_positions_value"]), 37.5)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "holdings.json"
            publish(path, raw)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            server = create_server(path, "K" * 32)
            port = server.add_insecure_port("127.0.0.1:0")
            server.start()
            try:
                with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
                    client = PortfolioClient(channel, "K" * 32)
                    self.assertEqual(client.read(), raw)
                    with self.assertRaises(ValueError) as error:
                        PortfolioClient(channel, "N" * 32).read()
                    self.assertEqual(error.exception.__cause__.code(), grpc.StatusCode.PERMISSION_DENIED)
                    publish(path, b"{}")
                    with self.assertRaises(ValueError):
                        client.read()
            finally:
                server.stop(0).wait()
