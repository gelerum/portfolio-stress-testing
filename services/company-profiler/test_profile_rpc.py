import os
from unittest import TestCase, skipUnless
from unittest.mock import Mock, call

import grpc
from profile_client import ProfileClient
from profile_rpc import create_server, pb, rpc
from profile_store import ProfileStore


def test_rpc_queues_only_missing_shares_and_bonds():
    store, fetch = Mock(), Mock()
    known = {'ticker': 'LKOH', 'factors': {'oil': 'sourced context'}}
    store.read.return_value = {'known-share': known}
    server = create_server(store, 'P' * 32, fetch)
    port = server.add_insecure_port('127.0.0.1:0')
    server.start()
    try:
        with grpc.insecure_channel(f'127.0.0.1:{port}') as channel:
            client = ProfileClient(channel, 'P' * 32)
            pos = [{'instrument_uid': uid, 'ticker': ticker, 'instrument_type': kind}
                   for uid, ticker, kind in [('known-share', 'LKOH', 'share'), ('missing-share', 'TATN', 'share'),
                                             ('missing-bond', 'SU26238RMFS4', 'bond'), ('skipped', 'SBMM', 'etf')]]
            assert client(pos, '2026-03-01T00:00:00Z') == {'known-share': known}
            assert fetch.submit.call_args_list == [call('missing-share', 'TATN', 'share'),
                                                   call('missing-bond', 'SU26238RMFS4', 'bond')]
    finally:
        server.stop(0).wait()


@skipUnless(os.getenv("PROFILE_TEST_POSTGRES") == "1", "requires an isolated PostgreSQL database")
class PostgreSQLProfileTests(TestCase):
    def test_exact_identity_immutable_versions_and_cutoff_over_rpc(self):
        store = ProfileStore()
        store.initialize()
        old = {"instrument_uid": "uid-1", "ticker": "LKOH", "version": 1,
               "available_at": "2026-01-01T00:00:00+00:00", "source_url": "https://example.test/issuer",
               "factors": {"brent": "earlier source"}, "instrument_name": "Issuer",
               "metadata_captured_at": "2026-02-01T00:00:00+00:00"}
        new = {**old, "version": 2, "available_at": "2026-03-01T00:00:00+00:00", "factors": {"brent": "later"}}
        store.ingest([new, old])
        store.ingest([old])
        with self.assertRaises(ValueError):
            store.ingest([{**old, "factors": {"brent": "changed"}}])
        server = create_server(store, "P" * 32)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        try:
            with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
                request = pb.ProfileRequest(as_of=old["available_at"])
                with self.assertRaises(grpc.RpcError) as error:
                    rpc.CompanyProfilerStub(channel).GetProfiles(request, timeout=2)
                self.assertEqual(error.exception.code(), grpc.StatusCode.PERMISSION_DENIED)
                client = ProfileClient(channel, "P" * 32)
                pos = {"instrument_uid": "uid-1", "ticker": "LKOH", "instrument_type": "share"}
                actual = client([pos], old["available_at"])["uid-1"]
                self.assertEqual(actual["version"], 1)
                self.assertNotIn("instrument_name", actual)
                self.assertEqual(client([pos], new["available_at"])["uid-1"], new)
                self.assertEqual(client([{**pos, "ticker": "OTHER"}], new["available_at"]), {})
        finally:
            server.stop(0).wait()
