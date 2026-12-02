"""Read point-in-time profiles and queue missing public instrument metadata."""

import hmac
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor

import grpc
import psycopg
from company_profile import _timestamp
from profile_fetch import MoexMetadata, ProfileQueue
from profile_store import ProfileStore

pb, rpc = grpc.protos_and_services("company_profiler/v1/profiler.proto")


def create_server(store, token, queue=None):
    if not re.fullmatch(r"[A-Za-z0-9]{32,}", token):
        raise ValueError("configure COMPANY_PROFILER_RPC_TOKEN")

    class Profiler(rpc.CompanyProfilerServicer):
        def GetProfiles(self, request, context):
            auth = [value for key, value in context.invocation_metadata() if key == "authorization"]
            if len(auth) != 1 or not auth[0].isascii() or not hmac.compare_digest(auth[0], "Bearer " + token):
                context.abort(grpc.StatusCode.PERMISSION_DENIED, "Company Profiler capability required")
            try:
                as_of = _timestamp(request.as_of)
                instruments = {item.uid: item.ticker for item in request.instruments}
                kinds = {item.uid: item.instrument_type or "share" for item in request.instruments}
                if (len(request.instruments) != len(instruments) or len(instruments) > 128
                        or not all(0 < len(uid) <= 128 and 0 < len(ticker) <= 128 for uid, ticker in instruments.items())
                        or not set(kinds.values()) <= {"share", "bond"}):
                    raise ValueError("invalid instruments")
            except ValueError:
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid profile lookup")
            try:
                selected = {uid: row for uid, row in store.read(instruments, as_of).items()
                            if row.get("instrument_type", "share") == kinds[uid]}
                raw = json.dumps(selected, ensure_ascii=False, allow_nan=False).encode()
            except psycopg.Error:
                context.abort(grpc.StatusCode.UNAVAILABLE, "company profile store unavailable")
            if len(raw) > 1024 * 1024:
                context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "profile response too large")
            if queue is not None:
                for uid, ticker in instruments.items():
                    if uid not in selected:
                        queue.submit(uid, ticker, kinds[uid])
            return pb.Profiles(profiles_json=raw)

    server = grpc.server(ThreadPoolExecutor(max_workers=4), maximum_concurrent_rpcs=4)
    rpc.add_CompanyProfilerServicer_to_server(Profiler(), server)
    return server


if __name__ == "__main__":
    store = ProfileStore()
    store.initialize()
    queue = ProfileQueue(store, MoexMetadata(cafile=os.environ.get("COMPANY_PROFILER_MOEX_CA_BUNDLE")))
    server = create_server(store, os.environ["COMPANY_PROFILER_RPC_TOKEN"], queue)
    server.add_insecure_port("0.0.0.0:50059")
    server.start()
    server.wait_for_termination()
