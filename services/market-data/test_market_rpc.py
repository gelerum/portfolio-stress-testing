import hashlib
import json

import pytest

grpc = pytest.importorskip("grpc")
pytest.importorskip("grpc_tools")
from market_rpc import create_server, pb, rpc


@pytest.fixture
def endpoint(monkeypatch, tmp_path):
    path = tmp_path / "history.json"
    monkeypatch.setenv("MARKET_DATA_HISTORY_PATH", str(path))
    monkeypatch.setattr("history.load_observations", lambda *a: pytest.fail("live provider called"))
    server = create_server("S" * 32, "P" * 32)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
            yield rpc.MarketDataStub(channel), path
    finally:
        server.stop(0).wait()


def access(token):
    return {"metadata": (("authorization", "Bearer " + token * 32),), "timeout": 5}


def test_read_only_rpc_keeps_the_same_archive_cut(endpoint):
    client, path = endpoint
    dataset = "fred.brent_spot"
    binding = pb.Binding(dataset=dataset, unit="USD/bbl")
    request = pb.SnapshotRequest(history_start="2022-01-01", simulation_start="2022-01-04",
                                 bindings={"brent": binding}, baselines={"seed": binding})
    probe = pb.ArchiveRequest(as_of="2022-01-03")
    assert not client.CheckArchive(probe, **access("P")).available
    with pytest.raises(grpc.RpcError) as error:
        client.PrepareSnapshot(request, **access("P"))
    assert error.value.code() == grpc.StatusCode.PERMISSION_DENIED
    with pytest.raises(grpc.RpcError) as error:
        client.PrepareSnapshot(request, **access("S"))
    assert error.value.code() == grpc.StatusCode.FAILED_PRECONDITION
    path.write_text(json.dumps({"schema_version": 1, "start": "2022-01-01", "through": "2022-01-05",
        "series": {dataset: [{"provider": "alfred", "unit": "USD/bbl", "source_url": "https://example.test/",
            "params": {}, "frequency": "daily", "published_at": None, "observations": [
                ["2022-01-03", 80, "2022-01-03", "2022-01-04"], ["2022-01-03", 85, "2022-01-05", None],
            ]}]}}))
    assert client.CheckArchive(probe, **access("P")).available
    request.bindings["brent"].lags.append(1)
    result = client.PrepareSnapshot(request, **access("S"))
    snapshot = json.loads(result.snapshot_json)
    assert list(snapshot["series"]) == ["brent"]
    row, = snapshot["series"]["brent"]["rows"]
    assert row["value"] == result.baselines["seed"].value == 80
    assert row["available_at"] == snapshot["cutoff"] == "2022-01-04T00:00:00+00:00"
    assert result == client.PrepareSnapshot(request, **access("S"))
    coverage = client.CheckCoverage(request, **access("P"))
    assert coverage.baselines == result.baselines
    lagged, = coverage.exact_lagged_observations["brent"].rows
    assert (lagged.dataset, lagged.day, lagged.value) == (dataset, "2022-01-03", 80)
    assert coverage.snapshot_sha256 == hashlib.sha256(result.snapshot_json).digest()
    with pytest.raises(grpc.RpcError) as error:
        client.CheckCoverage(request, **access("S"))
    assert error.value.code() == grpc.StatusCode.PERMISSION_DENIED
    request.observation_as_of = "2022-01-02"
    with pytest.raises(grpc.RpcError) as error:
        client.CheckCoverage(request, **access("P"))
    assert error.value.code() == grpc.StatusCode.FAILED_PRECONDITION
    request.observation_as_of = "2022-01-04"
    with pytest.raises(grpc.RpcError) as error:
        client.CheckCoverage(request, **access("P"))
    assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT


def test_recovery_rpc_publishes_to_snapshot_only_after_verification(endpoint, monkeypatch, tmp_path):
    from close_recovery import Store, work_once

    client, path = endpoint
    path.write_text('{"schema_version":1,"start":"2022-01-01","through":"2025-11-30","series":{}}')
    recovery = tmp_path / 'recovery.sqlite'
    monkeypatch.setenv('MARKET_CLOSE_RECOVERY_DB', str(recovery))
    Store(recovery).initialize()
    move = pb.EquityCloseMoveRequest(ticker='SBER', day='2025-11-28', as_of='2025-11-29')
    query = pb.SnapshotRequest(history_start='2025-11-27', simulation_start='2025-11-30',
        bindings={'close': pb.Binding(dataset='moex.close.SBER', unit='RUB/share', lags=[2])})
    with pytest.raises(grpc.RpcError) as pending:
        client.EquityCloseMove(move, **access('P'))
    assert pending.value.details() == 'market_data_recovery_pending'
    rows = '{"2025-11-27":"300","2025-11-28":"303"}'
    assert work_once(Store(recovery), 'search', reader=lambda *_: (rows, 'a' * 64))
    with pytest.raises(grpc.RpcError) as missing:
        client.PrepareSnapshot(query, **access('S'))
    assert missing.value.code() == grpc.StatusCode.FAILED_PRECONDITION
    assert work_once(Store(recovery), 'verify', reader=lambda *_: (rows, 'b' * 64))
    result = client.EquityCloseMove(move, **access('P'))
    assert (result.previous_close, result.close) == (300, 303)
    response = client.PrepareSnapshot(query, **access('S'))
    series = json.loads(response.snapshot_json)['series']['close']
    assert 'iss.moex.com' in series['source']
    assert [row['value'] for row in series['rows']] == [300, 303]
    query.observation_as_of = '2025-11-28'
    with pytest.raises(grpc.RpcError) as early:
        client.PrepareSnapshot(query, **access('S'))
    assert early.value.code() == grpc.StatusCode.FAILED_PRECONDITION


def test_equity_move_requires_exact_closes_available_at_cutoff(endpoint):
    client, path = endpoint
    path.write_text(json.dumps({"schema_version": 1, "start": "2022-01-01", "through": "2022-01-06",
        "series": {"moex.close.SBER": [{"unit": "RUB", "params": {"ticker": "SBER", "kind": "share"}, "published_at": None,
            "observations": [["2022-01-03", 285.11, "2022-01-03", None],
                             ["2022-01-04", 288.6, "2022-01-05", None]]}]}}))
    request = pb.EquityCloseMoveRequest(ticker="SBER", day="2022-01-04", as_of="2022-01-04")
    with pytest.raises(grpc.RpcError) as error:
        client.EquityCloseMove(request, **access("S"))
    assert error.value.code() == grpc.StatusCode.PERMISSION_DENIED
    with pytest.raises(grpc.RpcError) as error:
        client.EquityCloseMove(request, **access("P"))
    assert error.value.code() == grpc.StatusCode.FAILED_PRECONDITION
    request.as_of = "2022-01-05"
    result = client.EquityCloseMove(request, **access("P"))
    assert (result.previous_day, result.previous_close, result.close) == ("2022-01-03", 285.11, 288.6)
    request.day = "2022-01-05"
    with pytest.raises(grpc.RpcError) as error:
        client.EquityCloseMove(request, **access("P"))
    assert error.value.code() == grpc.StatusCode.FAILED_PRECONDITION
