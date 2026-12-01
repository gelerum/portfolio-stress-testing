"""Live restart check. Run inside Simulation Service, passing the original report JSON on stdin."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import sys
from uuid import UUID, uuid4

import grpc
import psycopg
from google.protobuf.json_format import Parse

from t_simulation_service.report_store import pb, rpc
from t_simulation_service.result_delivery import MAX_REPORT_BYTES


def expect_error(method, request, auth, code):
    try:
        method(request, metadata=auth, timeout=10)
    except grpc.RpcError as exc:
        assert exc.code() == code, exc
    else:
        raise AssertionError(f"expected {code.name}")


def check(original, after_restart):
    key = pb.ReportKey(run_id=original.context.run_id)
    auth = (("authorization", "Bearer " + os.environ["SIMULATION_AGENT_TOKEN"]),)
    options = (("grpc.max_send_message_length", MAX_REPORT_BYTES), ("grpc.max_receive_message_length", MAX_REPORT_BYTES))
    with grpc.insecure_channel("127.0.0.1:50052", options=options) as channel:
        grpc.channel_ready_future(channel).result(timeout=30)
        store = rpc.ReportStoreStub(channel)
        if after_restart:
            # Read before any attempt to save. A retry must not hide lost state.
            recovered = store.GetReport(key, metadata=auth, timeout=10)
            assert recovered == original
        else:
            expect_error(store.GetReport, key, auth, grpc.StatusCode.NOT_FOUND)
        with ThreadPoolExecutor(max_workers=2) as workers:
            futures = [workers.submit(store.SaveReport, original, metadata=auth, timeout=10) for _ in range(2)]
            receipts = [future.result() for future in futures]
        assert all(receipt.run_id == key.run_id for receipt in receipts)
        assert sum(receipt.created for receipt in receipts) == (0 if after_restart else 1)
        changed = pb.RunReport()
        changed.CopyFrom(original)
        changed.context.assumptions.append("conflicting retry")
        expect_error(store.SaveReport, changed, auth, grpc.StatusCode.ALREADY_EXISTS)
        expect_error(store.GetReport, pb.ReportKey(run_id=str(uuid4())), auth, grpc.StatusCode.NOT_FOUND)
        expect_error(store.GetReport, pb.ReportKey(run_id="invalid"), auth, grpc.StatusCode.INVALID_ARGUMENT)
        expect_error(store.GetReport, key, (), grpc.StatusCode.PERMISSION_DENIED)
        expect_error(store.SaveReport, original, (), grpc.StatusCode.PERMISSION_DENIED)
        saved = store.GetReport(key, metadata=auth, timeout=10)
        payload = saved.SerializeToString(deterministic=True)
        assert payload == original.SerializeToString(deterministic=True)
    with psycopg.connect(password=os.environ["POSTGRES_PASSWORD"]) as conn:
        count, = conn.execute("SELECT count(*) FROM run_reports WHERE run_id = %s", (UUID(key.run_id),)).fetchone()
    assert count == 1
    return {"run_id": key.run_id, "rows": count, "created": [r.created for r in receipts],
            "sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--after-restart", action="store_true")
    args = parser.parse_args()
    print(json.dumps(check(Parse(sys.stdin.buffer.read(), pb.RunReport()), args.after_restart)))
