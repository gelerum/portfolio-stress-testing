import json
import logging

import grpc

LOG = logging.getLogger(__name__)


class ProfileClient:
    def __init__(self, channel, token):
        self.pb, rpc = grpc.protos_and_services("company_profiler/v1/profiler.proto")
        self.stub = rpc.CompanyProfilerStub(channel)
        self.metadata = (("authorization", "Bearer " + token),)

    def __call__(self, positions, as_of):
        instruments = {p["instrument_uid"]: (p["ticker"], p["instrument_type"]) for p in positions
                       if p["instrument_type"] in {"share", "bond"}}
        if not instruments:
            return {}
        request = self.pb.ProfileRequest(as_of=as_of, instruments=[
            self.pb.Instrument(uid=uid, ticker=ticker, instrument_type=kind)
            for uid, (ticker, kind) in instruments.items()])
        try:
            raw = self.stub.GetProfiles(request, metadata=self.metadata, timeout=3).profiles_json
            selected = json.loads(raw)
            if not isinstance(selected, dict) or any(
                uid not in instruments or (p["ticker"], p.get("instrument_type", "share")) != instruments[uid]
                for uid, p in selected.items()
            ):
                raise ValueError("unexpected profiles")
            return selected
        except (grpc.RpcError, ValueError, KeyError, TypeError):
            LOG.warning("Company Profiler unavailable; using static factors")
            return {}
