"""Serve the operator-published holdings snapshot without touching the broker."""

import hashlib
import hmac
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import grpc
from portfolio_snapshot import parse_portfolio

pb, rpc = grpc.protos_and_services("portfolio/v1/portfolio.proto")


def create_server(path, token):
    if not re.fullmatch(r"[A-Za-z0-9]{32,}", token):
        raise ValueError("configure PORTFOLIO_RPC_TOKEN")

    class Portfolio(rpc.PortfolioServicer):
        def GetSnapshot(self, request, context):
            auth = [value for key, value in context.invocation_metadata() if key == "authorization"]
            if len(auth) != 1 or not auth[0].isascii() or not hmac.compare_digest(auth[0], "Bearer " + token):
                context.abort(grpc.StatusCode.PERMISSION_DENIED, "Portfolio capability required")
            try:
                with path.open("rb") as stream:
                    raw = stream.read(256 * 1024 + 1)
                parse_portfolio(raw)
            except (OSError, ValueError, KeyError, TypeError, ArithmeticError, RecursionError):
                context.abort(grpc.StatusCode.FAILED_PRECONDITION, "portfolio snapshot unavailable")
            return pb.Snapshot(holdings_json=raw, sha256=hashlib.sha256(raw).digest())

    server = grpc.server(ThreadPoolExecutor(max_workers=4), maximum_concurrent_rpcs=4)
    rpc.add_PortfolioServicer_to_server(Portfolio(), server)
    return server


if __name__ == "__main__":
    server = create_server(Path(os.environ["PORTFOLIO_PATH"]), os.environ["PORTFOLIO_RPC_TOKEN"])
    server.add_insecure_port("0.0.0.0:50058")
    server.start()
    server.wait_for_termination()
