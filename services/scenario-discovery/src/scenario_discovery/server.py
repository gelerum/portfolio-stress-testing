"""Internal recommendation RPC. This service does not plan or run simulations."""

import hashlib
import hmac
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import DecimalException

import grpc

from .input_files.portfolio import process_portfolio
from .scenarios.discovery import discover
from .scenarios.global_events import normalized_markets
from .scenarios.retrieval import select_markets

pb, rpc = grpc.protos_and_services("discovery_rpc/v1/discovery.proto")
LOG = logging.getLogger(__name__)


def _id(snapshot_id, *identity):
    return hashlib.sha256(json.dumps([snapshot_id, *identity], ensure_ascii=False).encode()).hexdigest()


class DiscoveryService(rpc.ScenarioDiscoveryServicer):
    def __init__(self, token):
        if not token.isascii() or not token.isalnum() or len(token) < 32:
            raise ValueError("Set DISCOVERY_RPC_TOKEN to 32+ ASCII letters/digits")
        self.auth = f"Bearer {token}".encode()

    def Recommend(self, request, context):
        values = [value for key, value in context.invocation_metadata() if key == "authorization"]
        if len(values) != 1 or not hmac.compare_digest(values[0].encode(), self.auth):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Scenario Discovery capability required")
        try:
            if not 0 < len(request.portfolio_json) <= 256 * 1024:
                raise ValueError
            portfolio = json.loads(request.portfolio_json)
            if not isinstance(portfolio, dict):
                raise ValueError
            # Distinguish invalid caller input from downstream search or generation errors.
            process_portfolio(portfolio)
        except (ValueError, RecursionError, OverflowError, DecimalException):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid portfolio snapshot")
        try:
            result = discover({"portfolio": portfolio, "mode": "llm"})
        except (ValueError, OSError):
            context.abort(grpc.StatusCode.UNAVAILABLE, "Portfolio recommendations unavailable")
        snapshot = result["portfolio"]
        snapshot_id = snapshot["portfolio_snapshot_id"]
        response = pb.RecommendResponse(portfolio_snapshot_id=snapshot_id, position_count=len(snapshot["positions"]),
                                        valuation_date=snapshot["as_of"][:10])
        for item in result["scenarios"]:
            response.recommendations.add(kind=pb.Recommendation.PORTFOLIO,
                id=_id(snapshot_id, "portfolio", item["title"], sorted(item["source_ids"])),
                title=item["title"], description=item["description"], source_ids=item["source_ids"],
                assumptions=item["assumptions"])
        try:
            globals_ = normalized_markets(select_markets())
        except (ValueError, OSError, KeyError) as error:
            LOG.warning("Global recommendations unavailable: %s", type(error).__name__)
            globals_ = []
        for market_id, title in globals_:
            response.recommendations.add(kind=pb.Recommendation.GLOBAL,
                id=_id(snapshot_id, "global", market_id), title=title, description="Гипотеза рынка Polymarket",
                source_ids=[f"polymarket:{market_id}"])
        return response


def create_server(token):
    server = grpc.server(ThreadPoolExecutor(max_workers=2), maximum_concurrent_rpcs=2)
    rpc.add_ScenarioDiscoveryServicer_to_server(DiscoveryService(token), server)
    return server


def main():
    server = create_server(os.environ["DISCOVERY_RPC_TOKEN"])
    server.add_insecure_port(os.getenv("DISCOVERY_RPC_LISTEN", "0.0.0.0:50056"))
    server.start()
    server.wait_for_termination()


if __name__ == "__main__":
    main()
