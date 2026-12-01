"""HTTP entry point. In agent mode, Gateway does not run simulations."""

import json
import logging
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

LOG = logging.getLogger(__name__)


class AgentUnavailable(Exception):
    pass


class AgentRejected(Exception):
    def __init__(self, status, code):
        self.status = status
        self.code = code


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _point(point):
    return {
        "date": point.date,
        "baseRub": point.base_rub,
        "stressRub": point.stress_rub,
        "deltaRub": point.delta_rub,
        "deltaPct": point.delta_pct if point.HasField("delta_pct") else None,
    }


def _report(response, scenario_id):
    if response.scenario_id != scenario_id or not response.series or not response.HasField("coverage"):
        raise ValueError("incomplete scenario report")
    series = [_point(point) for point in response.series]
    return {
        "scenarioId": scenario_id,
        "title": response.title,
        "currency": "RUB",
        "startDate": series[0]["date"],
        "endDate": series[-1]["date"],
        "series": series,
        "end": series[-1],
        "worst": _point(response.worst) if response.HasField("worst") else None,
        "contributionDate": response.contribution_date,
        "positions": [{"ticker": p.ticker, "deltaRub": p.delta_rub} for p in response.positions],
        "coverage": {
            "modeledPositions": response.coverage.modeled_positions,
            "totalPositions": response.coverage.total_positions,
            "comparisonDates": response.coverage.comparison_dates,
        },
        "source": response.source,
        "limitations": list(response.limitations),
    }


class ScenarioClient:
    def __init__(self, channel, token):
        import grpc

        if not re.fullmatch(r"[A-Za-z0-9]{32,}", token):
            raise ValueError("configure SCENARIO_AGENT_GATEWAY_TOKEN (at least 32 ASCII letters/digits)")
        self.grpc = grpc
        self.pb, rpc = grpc.protos_and_services("scenario_agent/v1/scenario.proto")
        self.stub = rpc.ScenarioAgentStub(channel)
        self.metadata = (("authorization", f"Bearer {token}"),)

    def run(self, scenario_id, portfolio_snapshot_id):
        grpc = self.grpc
        try:
            response = self.stub.RunScenario(
                self.pb.RunScenarioRequest(
                    scenario_id=scenario_id, portfolio_snapshot_id=portfolio_snapshot_id
                ),
                timeout=25,
                metadata=self.metadata,
            )
        except grpc.RpcError as exc:
            status = exc.code()
            if status == grpc.StatusCode.NOT_FOUND:
                raise AgentRejected(422, "unsupported_scenario") from None
            if status == grpc.StatusCode.FAILED_PRECONDITION:
                raise AgentRejected(503, "data_unavailable") from None
            if status == grpc.StatusCode.DEADLINE_EXCEEDED:
                raise AgentRejected(504, "scenario_agent_timeout") from None
            if status == grpc.StatusCode.UNAVAILABLE:
                raise AgentUnavailable from None
            LOG.warning("Scenario Agent RPC failed: %s", status.name)
            raise AgentRejected(502, "scenario_agent_error") from None
        return _report(response, scenario_id)


def _encode(payload):
    return json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()


class DiscoveryClient:
    def __init__(self, channel, token, portfolio_path):
        import grpc

        self.pb, rpc = grpc.protos_and_services("discovery_rpc/v1/discovery.proto")
        self.stub = rpc.ScenarioDiscoveryStub(channel)
        self.metadata = (("authorization", f"Bearer {token}"),)
        self.portfolio_path = portfolio_path

    def catalog(self):
        import grpc

        with self.portfolio_path.open("rb") as stream:
            raw = stream.read(256 * 1024 + 1)
        if not 0 < len(raw) <= 256 * 1024:
            raise ValueError("Invalid configured portfolio size")
        try:
            response = self.stub.Recommend(self.pb.RecommendRequest(portfolio_json=raw),
                                           metadata=self.metadata, timeout=600)
        except grpc.RpcError as error:
            raise ValueError(f"Scenario Discovery unavailable: {error.code().name}") from error
        kinds = {self.pb.Recommendation.PORTFOLIO: "portfolio", self.pb.Recommendation.GLOBAL: "global"}
        return {"portfolioSnapshotId": response.portfolio_snapshot_id, "portfolioLabel": self.portfolio_path.stem,
                "positionCount": response.position_count, "valuationDate": response.valuation_date,
                "candidates": [{"id": item.id, "kind": kinds.get(item.kind), "title": item.title,
                                "reason": item.description, "endDate": "не задан", "available": False}
                               for item in response.recommendations]}


def handler_for(client, catalog_path, discovery=None):
    class Gateway(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5)
            super().setup()

        def _send(self, status, body):
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _error(self, status, code):
            self._send(status, _encode({"code": code}))

        def _catalog(self):
            if discovery is not None:
                catalog = discovery.catalog()
            else:
                with catalog_path.open("rb") as stream:
                    raw = stream.read(64 * 1024 + 1)
                if len(raw) > 64 * 1024:
                    raise ValueError("catalog too large")
                catalog = json.loads(raw, object_pairs_hook=_unique_object)
            portfolio_fields = ("portfolioSnapshotId", "portfolioLabel", "valuationDate")
            if (
                not isinstance(catalog, dict)
                or not all(isinstance(catalog.get(key), str) and catalog[key] for key in portfolio_fields)
                or type(catalog.get("positionCount")) is not int
                or catalog["positionCount"] < 0
            ):
                raise ValueError("invalid catalog portfolio")
            candidate_fields = ("id", "title", "reason", "endDate")
            candidates = catalog.get("candidates")
            if (
                not isinstance(candidates, list)
                or any(
                    not isinstance(item, dict)
                    or not all(isinstance(item.get(key), str) and item[key] for key in candidate_fields)
                    or type(item.get("available")) is not bool
                    for item in candidates
                )
                or len({item["id"] for item in candidates}) != len(candidates)
            ):
                raise ValueError("invalid catalog candidates")
            return {
                **{key: catalog[key] for key in portfolio_fields},
                "positionCount": catalog["positionCount"],
                "customScenarioSupported": False,
                **({"mode": "recommendations"} if discovery is not None else {}),
                "candidates": [
                    {**{key: item[key] for key in (*candidate_fields, "available")},
                     **({"kind": item["kind"]} if item.get("kind") in ("portfolio", "global") else {})}
                    for item in candidates
                ],
            }

        def do_GET(self):
            if urlsplit(self.path).path != "/api/v1/scenarios":
                return self._error(404, "not_found")
            try:
                body = _encode(self._catalog())
            except (OSError, ValueError, RecursionError):
                return self._error(503, "scenario_catalog_unavailable")
            self._send(200, body)

        def do_POST(self):
            if urlsplit(self.path).path != "/api/v1/runs":
                return self._error(404, "not_found")
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 8192 or self.headers.get_content_type() != "application/json":
                    raise ValueError("invalid body")
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("truncated body")
                request = json.loads(raw, object_pairs_hook=_unique_object)
                if not isinstance(request, dict) or set(request) != {"portfolioSnapshotId", "scenarioId"}:
                    raise ValueError("expected only portfolio and scenario IDs")
                if not all(
                    isinstance(value, str) and 0 < len(value) <= 128 and value == value.strip()
                    for value in request.values()
                ):
                    raise ValueError("invalid ID")
            except (OSError, ValueError, RecursionError):
                return self._error(400, "invalid_request")
            if discovery is not None:
                return self._error(503, "data_unavailable")
            try:
                catalog = self._catalog()
            except (OSError, ValueError, RecursionError):
                return self._error(503, "scenario_catalog_unavailable")
            portfolio, scenario = request["portfolioSnapshotId"], request["scenarioId"]
            if portfolio != catalog["portfolioSnapshotId"]:
                return self._error(409, "unknown_portfolio")
            candidate = next((item for item in catalog["candidates"] if item["id"] == scenario), None)
            if candidate is None:
                return self._error(422, "unsupported_scenario")
            if client is None or not candidate["available"]:
                return self._error(503, "data_unavailable")
            try:
                body = _encode(client.run(scenario, portfolio))
            except AgentRejected as exc:
                return self._error(exc.status, exc.code)
            except AgentUnavailable:
                return self._error(503, "scenario_agent_unavailable")
            except ValueError:
                LOG.warning("Scenario Agent returned an invalid report")
                return self._error(502, "invalid_scenario_report")
            self._send(200, body)

    return Gateway


def main():
    address = os.environ.get("GATEWAY_HOST", "127.0.0.1")
    port = int(os.environ.get("GATEWAY_PORT", "8000"))
    mode = os.environ.get("GATEWAY_MODE", "demo")
    if mode == "catalog":
        with ThreadingHTTPServer((address, port), handler_for(None, Path(os.environ["SCENARIO_CATALOG_PATH"]))) as server:
            server.serve_forever()
        return
    if mode == "demo":
        from demo_gateway import Gateway

        with ThreadingHTTPServer((address, port), Gateway) as server:
            server.serve_forever()
        return
    if mode not in ("agent", "discovery"):
        raise ValueError("GATEWAY_MODE must be demo, agent, catalog or discovery")
    import grpc

    if mode == "discovery":
        with grpc.insecure_channel(os.getenv("DISCOVERY_RPC_TARGET", "scenario-discovery-rpc:50056")) as channel:
            discovery = DiscoveryClient(channel, os.environ["DISCOVERY_RPC_TOKEN"],
                                        Path(os.environ["DISCOVERY_PORTFOLIO_PATH"]))
            with ThreadingHTTPServer((address, port), handler_for(None, None, discovery)) as server:
                server.serve_forever()
        return

    with grpc.insecure_channel(os.environ.get("SCENARIO_AGENT_TARGET", "scenario-agent:50053")) as channel:
        client = ScenarioClient(channel, os.environ["SCENARIO_AGENT_GATEWAY_TOKEN"])
        handler = handler_for(client, Path(os.environ["SCENARIO_CATALOG_PATH"]))
        with ThreadingHTTPServer((address, port), handler) as server:
            server.serve_forever()


if __name__ == "__main__":
    main()
