"""Internal recommendation RPC. This service does not plan or run simulations."""

import hashlib
import hmac
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import DecimalException
from time import monotonic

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
    def __init__(self, token, profile_reader=None, close_move_reader=None):
        if not token.isascii() or not token.isalnum() or len(token) < 32:
            raise ValueError("Set DISCOVERY_RPC_TOKEN to 32+ ASCII letters/digits")
        self.auth = f"Bearer {token}".encode()
        self.profile_reader = profile_reader
        self.close_move_reader = close_move_reader

    def Recommend(self, request, context):
        values = [value for key, value in context.invocation_metadata() if key == "authorization"]
        if len(values) != 1 or not hmac.compare_digest(values[0].encode(), self.auth):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Scenario Discovery capability required")
        try:
            if not 0 < len(request.portfolio_json) <= 256 * 1024:
                raise ValueError
            portfolio = json.loads(request.portfolio_json)
            if not isinstance(portfolio, dict):
                raise TypeError
            # Distinguish invalid caller input from downstream search or generation errors.
            process_portfolio(portfolio)
        except (TypeError, ValueError, RecursionError, OverflowError, DecimalException):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid portfolio snapshot")
        started = monotonic()
        try:
            result = discover({"portfolio": portfolio, "mode": "llm"}, self.profile_reader,
                              self.close_move_reader)
        except (ValueError, OSError) as exc:
            LOG.warning("Portfolio recommendations unavailable: %s", type(exc).__name__)
            context.abort(grpc.StatusCode.UNAVAILABLE, "Portfolio recommendations unavailable")
        snapshot = result["portfolio"]
        snapshot_id = snapshot["portfolio_snapshot_id"]
        response = pb.RecommendResponse(portfolio_snapshot_id=snapshot_id, position_count=len(snapshot["positions"]),
                                        valuation_date=snapshot["as_of"][:10])
        for item in result["scenarios"]:
            response.recommendations.add(kind=pb.Recommendation.PORTFOLIO,
                id=_id(snapshot_id, "portfolio", item["title"], sorted(item["source_ids"])),
                title=item["title"], description=item["description"], source_ids=item["source_ids"],
                assumptions=item["assumptions"], event_context=item.get("event_context", ""),
                outcomes=[pb.Outcome(**outcome) for outcome in item.get("outcomes", [])])
        portfolio_done = monotonic()
        try:
            globals_ = normalized_markets(select_markets())
        except (ValueError, OSError, KeyError) as error:
            LOG.warning("Global recommendations unavailable: %s", type(error).__name__)
            globals_ = []
        for market_id, title in globals_:
            response.recommendations.add(kind=pb.Recommendation.GLOBAL,
                id=_id(snapshot_id, "global", market_id), title=title, description="Гипотеза рынка Polymarket",
                source_ids=[f"polymarket:{market_id}"])
        LOG.info("Discovery recommendations: portfolio=%.2fs global=%.2fs cards=%d",
                 portfolio_done - started, monotonic() - portfolio_done, len(response.recommendations))
        return response


def create_server(token, profile_reader=None, close_move_reader=None):
    server = grpc.server(ThreadPoolExecutor(max_workers=2), maximum_concurrent_rpcs=2)
    rpc.add_ScenarioDiscoveryServicer_to_server(DiscoveryService(token, profile_reader, close_move_reader), server)
    return server


def main():
    from contextlib import ExitStack

    logging.basicConfig(level=logging.INFO)
    with ExitStack() as stack:
        profile_reader = None
        if target := os.getenv("COMPANY_PROFILER_RPC_TARGET"):
            from profile_client import ProfileClient

            channel = stack.enter_context(grpc.insecure_channel(target))
            profile_reader = ProfileClient(channel, os.environ["COMPANY_PROFILER_RPC_TOKEN"])
        elif path := os.getenv("COMPANY_PROFILES_PATH"):
            from functools import partial
            from pathlib import Path

            from company_profile import read_profiles

            profile_reader = partial(read_profiles, Path(path))
        close_move_reader = None
        if target := os.getenv("MARKET_DATA_RPC_TARGET"):
            market_pb, market_rpc = grpc.protos_and_services("market_data/v1/market.proto")
            market = market_rpc.MarketDataStub(stack.enter_context(grpc.insecure_channel(target)))
            meta = (("authorization", "Bearer " + os.environ["MARKET_DATA_PROBE_TOKEN"]),)

            def close_move_reader(ticker, day, cutoff):
                try:
                    return market.EquityCloseMove(market_pb.EquityCloseMoveRequest(ticker=ticker,
                        day=day.isoformat(), as_of=cutoff.isoformat()), metadata=meta, timeout=2)
                except grpc.RpcError as error:
                    LOG.info("Market close evidence unavailable: %s", error.code().name)
                    return None

        server = create_server(os.environ["DISCOVERY_RPC_TOKEN"], profile_reader, close_move_reader)
        server.add_insecure_port(os.getenv("DISCOVERY_RPC_LISTEN", "0.0.0.0:50056"))
        server.start()
        server.wait_for_termination()


if __name__ == "__main__":
    main()
