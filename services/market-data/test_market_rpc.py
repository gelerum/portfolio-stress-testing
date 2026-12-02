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
