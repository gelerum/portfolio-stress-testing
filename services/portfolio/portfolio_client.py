"""Read exact validated snapshot bytes from the Portfolio service."""

import hashlib

import grpc


class PortfolioClient:
    def __init__(self, channel, token):
        pb, rpc = grpc.protos_and_services("portfolio/v1/portfolio.proto")
        self.request = pb.SnapshotRequest()
        self.stub = rpc.PortfolioStub(channel)
        self.metadata = (("authorization", "Bearer " + token),)
        self.stem = "Portfolio"

    def read(self):
        try:
            response = self.stub.GetSnapshot(self.request, metadata=self.metadata, timeout=3)
        except grpc.RpcError as exc:
            raise ValueError("Portfolio RPC unavailable") from exc
        if hashlib.sha256(response.holdings_json).digest() != response.sha256:
            raise ValueError("Portfolio RPC digest mismatch")
        return response.holdings_json
