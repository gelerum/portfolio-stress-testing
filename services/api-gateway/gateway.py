"""HTTP entry point. In agent mode, Gateway does not run simulations."""

import hashlib
import hmac
import json
import logging
import os
import re
from collections import OrderedDict
from concurrent.futures import Future
from datetime import datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.parse import parse_qs, urlsplit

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
    payload = {
        "scenarioId": scenario_id,
        "runId": response.run_id,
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
    from google.protobuf.json_format import MessageToDict

    for field in ("decision", "passport"):
        if response.HasField(field):
            payload[field] = MessageToDict(getattr(response, field), always_print_fields_with_no_presence=True)
    return payload


class ScenarioClient:
    def __init__(self, channel, token, *, runner_channel=None, runner_token=None):
        import grpc

        if not re.fullmatch(r"[A-Za-z0-9]{32,}", token):
            raise ValueError("configure SCENARIO_AGENT_GATEWAY_TOKEN (at least 32 ASCII letters/digits)")
        self.grpc = grpc
        self.pb, rpc = grpc.protos_and_services("scenario_agent/v1/scenario.proto")
        self.stub = rpc.ScenarioAgentStub(channel)
        self.metadata = (("authorization", f"Bearer {token}"),)
        self.runner = self.stub
        self.run_metadata = self.metadata
        self.receipt_key = None
        if runner_channel is not None:
            if not runner_token or runner_token == token or not re.fullmatch(r"[A-Za-z0-9]{32,}", runner_token):
                raise ValueError("configure a separate SIMULATION_GATEWAY_TOKEN")
            self.runner = rpc.ScenarioRunnerStub(runner_channel)
            self.run_metadata = (("authorization", f"Bearer {runner_token}"),)
            self.receipt_key = hmac.digest(runner_token.encode(), b"report-read-v1", "sha256")

    def _receipt(self, run_id, portfolio_sha256):
        return hmac.digest(self.receipt_key, run_id.encode("ascii") + portfolio_sha256, "sha256").hex()

    def saved(self, run_id, portfolio_sha256, receipt):
        if (self.receipt_key is None or not re.fullmatch(r"[0-9a-f]{64}", receipt)
                or not hmac.compare_digest(receipt, self._receipt(run_id, portfolio_sha256))):
            raise AgentRejected(404, "report_not_found")
        try:
            response = self.runner.GetSavedReport(self.pb.SavedReportRequest(
                run_id=run_id, portfolio_sha256=portfolio_sha256), metadata=self.run_metadata, timeout=5)
        except self.grpc.RpcError as exc:
            status = exc.code()
            if status == self.grpc.StatusCode.NOT_FOUND:
                raise AgentRejected(404, "report_not_found") from None
            raise AgentRejected(503, "report_unavailable") from None
        if response.run_id != run_id or not response.HasField("passport"):
            raise ValueError("unexpected saved report")
        return _report(response, response.scenario_id)

    def supported(self, portfolio_snapshot_id, portfolio_sha256):
        try:
            response = self.stub.ListSupported(self.pb.SupportedRequest(
                portfolio_snapshot_id=portfolio_snapshot_id, portfolio_sha256=portfolio_sha256),
                metadata=self.metadata, timeout=3)
        except self.grpc.RpcError as error:
            LOG.warning("Scenario eligibility unavailable: %s", error.code().name)
            return {}
        return {item.scenario_id: {"id": item.scenario_id, "title": item.title, "reason": item.description,
                                  "endDate": item.end_date, "kind": item.kind, "available": item.available,
                                  "sourceIds": list(item.source_ids), "assumptions": list(item.assumptions),
                                  "vetted": True,
                                  **({"variantGroup": item.variant_group, "groupTitle": item.group_title,
                                      "groupDescription": item.group_description, "variantLabel": item.variant_label}
                                     if item.variant_group else {})} for item in response.scenarios}

    def run(self, scenario_id, portfolio_snapshot_id, portfolio_sha256, *, description="", recommendation=b""):
        grpc = self.grpc
        try:
            response = self.runner.RunScenario(
                self.pb.RunScenarioRequest(
                    scenario_id=scenario_id, portfolio_snapshot_id=portfolio_snapshot_id,
                    portfolio_sha256=portfolio_sha256, custom_description=description, recommendation_json=recommendation,
                ),
                timeout=590,
                metadata=self.run_metadata,
            )
        except grpc.RpcError as exc:
            status = exc.code()
            if description:
                detail = exc.details()
                if status == grpc.StatusCode.INVALID_ARGUMENT and detail in (
                        "custom_needs_parameters", "custom_shock_out_of_range", "custom_model_unavailable"):
                    raise AgentRejected(422, detail) from None
                if status == grpc.StatusCode.NOT_FOUND:
                    raise AgentRejected(422, "custom_template_unavailable") from None
            if status == grpc.StatusCode.NOT_FOUND:
                raise AgentRejected(422, "unsupported_scenario") from None
            if status == grpc.StatusCode.FAILED_PRECONDITION:
                if exc.details() in ("module_review_failed", "recommendation_plan_unavailable"):
                    raise AgentRejected(422, exc.details()) from None
                raise AgentRejected(503, "data_unavailable") from None
            if status == grpc.StatusCode.DEADLINE_EXCEEDED:
                raise AgentRejected(504, "scenario_agent_timeout") from None
            if status == grpc.StatusCode.UNAVAILABLE:
                raise AgentUnavailable from None
            LOG.warning("Scenario Agent RPC failed: %s", status.name)
            raise AgentRejected(502, "scenario_agent_error") from None
        if description:
            if not _valid_run_id(response.run_id):
                raise ValueError("unexpected custom report ID")
            scenario_id = f"custom-{response.run_id}"
        payload = _report(response, scenario_id)
        if self.receipt_key is not None and "passport" in payload and _valid_run_id(response.run_id):
            payload["reportReceipt"] = self._receipt(response.run_id, portfolio_sha256)
        return payload


def _valid_run_id(value):
    return re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value) is not None


def _encode(payload):
    return json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()


def _read_portfolio_bytes(path):
    if not isinstance(path, Path):
        return path.read()
    with path.open("rb") as stream:
        raw = stream.read(256 * 1024 + 1)
    if not 0 < len(raw) <= 256 * 1024:
        raise ValueError("Invalid configured portfolio size")
    return raw


def _demo_holdings(raw):
    doc = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(doc, dict) or doc.get("synthetic_holdings") is not True:
        return None
    if doc.get("valuation_currency") != "RUB" or not 1 <= len(doc["positions"]) <= 128:
        raise ValueError("invalid demo portfolio")
    positions = []
    summed = Decimal(0)
    for row in doc["positions"]:
        ticker = row["ticker"]
        value = Decimal(str(row["position_value_in_valuation_currency"]))
        if (not re.fullmatch(r"[A-Z0-9_]{1,24}", ticker) or not value.is_finite() or not 0 <= value <= 10**12
                or row["instrument_type"] not in ("share", "etf", "bond")):
            raise ValueError("invalid demo position")
        summed += value
        positions.append({"ticker": ticker, "valueRub": float(value), "type": row["instrument_type"]})
    total = Decimal(str(doc["total_positions_value"]))
    if (not total.is_finite() or not 0 <= total <= 10**12 or total != summed
            or len({p["ticker"] for p in positions}) != len(positions)):
        raise ValueError("invalid demo portfolio total or duplicate position")
    as_of = datetime.fromisoformat(doc["as_of"]).date().isoformat()
    history = doc.get("demo_value_history", [])
    if not isinstance(history, list) or len(history) > 370:
        raise ValueError("invalid demo valuation history")
    valuations, previous = [], ""
    for mark in history:
        day = datetime.fromisoformat(mark["date"]).date().isoformat()
        value = Decimal(str(mark["valueRub"]))
        if not previous < day <= as_of or not value.is_finite() or not 0 <= value <= 10**12:
            raise ValueError("invalid demo valuation point")
        valuations.append({"date": day, "valueRub": float(value)})
        previous = day
    return {"asOf": as_of, "totalRub": float(total), "positions": positions,
            **({"history": valuations} if valuations else {})}


def _history_keys(item):
    name = re.sub(r"[\W_]+", " ", item["title"].casefold().replace("ё", "е")).strip()
    # Discovery can rephrase a hypothesis or cite an additional article on refresh.
    # Prefer new evidence instead of resurfacing cards with an already seen source.
    identities = ["id:" + item["id"], "title:" + name]
    identities.extend("source:" + source for source in sorted(set(item.get("source_ids", ()))))
    return [hashlib.sha256(value.encode()).hexdigest()[:24] for value in identities]


def _refresh_query(query):
    if len(query) > 6144:
        raise ValueError("refresh query too long")
    params = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=129)
    portfolio = params.get("forPortfolio", [])
    hidden = params.get("exclude", [])
    if (set(params) != {"forPortfolio", "exclude"} or len(portfolio) != 1 or not 1 <= len(portfolio[0]) <= 128
            or not all(re.fullmatch(r"[0-9a-f]{24}", key) for key in hidden)):
        raise ValueError("invalid scenario refresh request")
    return portfolio[0], set(hidden)


class DiscoveryClient:
    def __init__(self, channel, token, portfolio_path, scenario_client=None):
        import grpc

        self.pb, rpc = grpc.protos_and_services("discovery_rpc/v1/discovery.proto")
        self.stub = rpc.ScenarioDiscoveryStub(channel)
        self.metadata = (("authorization", f"Bearer {token}"),)
        self.portfolio_path = portfolio_path
        self.scenario_client = scenario_client
        self._issued = OrderedDict()
        self._issued_lock = Lock()
        self._discovery_lock = Lock()
        self._pending = {}

    def _recommend(self, raw, digest, portfolio_id):
        import grpc

        with self._discovery_lock:
            pending = self._pending.get(digest)
            leader = pending is None
            if leader:
                pending = self._pending[digest] = Future()
        if not leader:
            return pending.result()
        try:
            try:
                response = self.stub.Recommend(self.pb.RecommendRequest(portfolio_json=raw),
                                               metadata=self.metadata, timeout=600)
                if response.portfolio_snapshot_id != portfolio_id:
                    raise ValueError("Scenario Discovery returned a different portfolio")
            except (grpc.RpcError, ValueError):
                LOG.warning("Live Discovery unavailable; no replacement recommendations")
                response = None
            pending.set_result(response)
            return response
        except BaseException as error:
            pending.set_exception(error)
            raise
        finally:
            with self._discovery_lock:
                del self._pending[digest]

    def _issue(self, ownership, payload, ident):
        with self._issued_lock:
            self._issued[ident] = (ownership, payload, monotonic() + 3600)
            self._issued.move_to_end(ident)
            if len(self._issued) > 1024:
                self._issued.popitem(last=False)

    def selected_recommendation(self, portfolio_id, digest, ident):
        with self._issued_lock:
            issued = self._issued.get(ident)
            if issued and issued[0] == (portfolio_id, digest) and monotonic() < issued[2]:
                return issued[1]
        raise AgentRejected(422, "recommendation_expired")

    def catalog(self, portfolio_filter=None, excluded=()):
        raw = _read_portfolio_bytes(self.portfolio_path)
        portfolio = json.loads(raw, object_pairs_hook=_unique_object)
        if (not isinstance(portfolio, dict) or not isinstance(portfolio.get("portfolio_snapshot_id"), str)
                or not portfolio["portfolio_snapshot_id"] or not isinstance(portfolio.get("positions"), list)
                or not isinstance(portfolio.get("as_of"), str)):
            raise ValueError("Invalid configured portfolio")
        valuation_date = datetime.fromisoformat(portfolio["as_of"]).date().isoformat()
        portfolio_id = portfolio["portfolio_snapshot_id"]
        digest = hashlib.sha256(raw).digest()
        response = self._recommend(raw, digest, portfolio_id)
        kinds = {self.pb.Recommendation.PORTFOLIO: "portfolio", self.pb.Recommendation.GLOBAL: "global"}
        can_launch = self.scenario_client is not None and self.scenario_client.receipt_key is not None
        seen = set(excluded) if portfolio_filter == portfolio_id else set()
        candidates = []
        for item in response.recommendations if response else ():
            if item.kind not in kinds or not item.id or not item.title or not item.description or not item.source_ids:
                continue
            hypothesis = {"id": item.id, "kind": kinds[item.kind], "title": item.title,
                          "description": item.description, "source_ids": list(item.source_ids),
                          "assumptions": list(item.assumptions), "event_context": item.event_context,
                          "outcomes": [{"title": o.title, "portfolio_channel": o.portfolio_channel} for o in item.outcomes]}
            payload = json.dumps(hypothesis, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            if len(payload) > 16 * 1024:
                continue
            keys = _history_keys(hypothesis)
            if seen.intersection(keys):
                continue
            seen.update(keys)
            ident = "rec-" + hashlib.sha256(digest + payload).hexdigest()
            if can_launch:
                self._issue((portfolio_id, digest), payload, ident)
            candidates.append({"id": ident, "kind": hypothesis["kind"], "title": item.title, "reason": item.description,
                "endDate": "не задан", "available": can_launch, "planningRequired": True,
                "sourceIds": hypothesis["source_ids"], "assumptions": hypothesis["assumptions"], "historyKeys": keys,
                **({"eventContext": item.event_context, "outcomes": [
                    {"title": o.title, "channel": o.portfolio_channel} for o in item.outcomes]}
                    if item.event_context and item.outcomes else {})})
            if len(candidates) == 4:
                break
        label = "Учебный портфель" if portfolio.get("synthetic_holdings") is True else self.portfolio_path.stem
        return {"portfolioSnapshotId": portfolio_id, "portfolioLabel": label,
                "positionCount": len(portfolio["positions"]), "valuationDate": valuation_date,
                "hasUnmodeledBonds": portfolio.get("synthetic_holdings") is True and any(
                    row.get("instrument_type") == "bond" for row in portfolio["positions"]),
                "demoTickers": [row["ticker"] for row in portfolio["positions"] if isinstance(row, dict)
                                and isinstance(row.get("ticker"), str)][:8]
                if portfolio.get("synthetic_holdings") is True else [],
                "candidates": candidates,
                "recommendationsUnavailable": response is None,
                "customScenarioSupported": can_launch}


def handler_for(client, catalog_path, discovery=None, *, portfolio_path=None):
    if client is not None and portfolio_path is None:
        raise ValueError("Scenario Agent mode requires a local portfolio snapshot")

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

        def _catalog(self, refresh=None):
            if discovery is not None:
                catalog = discovery.catalog(*refresh) if refresh else discovery.catalog()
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
                **({"hasUnmodeledBonds": catalog["hasUnmodeledBonds"]}
                   if type(catalog.get("hasUnmodeledBonds")) is bool else {}),
                **({"demoTickers": catalog["demoTickers"]} if discovery is not None and catalog.get("demoTickers") else {}),
                "customScenarioSupported": discovery is not None and catalog.get("customScenarioSupported") is True,
                **({"mode": "recommendations"} if discovery is not None else {}),
                **({"recommendationsUnavailable": True} if catalog.get("recommendationsUnavailable") is True else {}),
                "candidates": [
                    {**{key: item[key] for key in (*candidate_fields, "available")},
                     **({"kind": item["kind"]} if item.get("kind") in ("portfolio", "global") else {}),
                     **({"instantaneous": True} if discovery is None and item.get("instantaneous") is True else {}),
                     **({"pendingApproval": True} if discovery is None and not item["available"]
                        and item.get("pendingApproval") is True else {}),
                     **({key: item[key] for key in ("sourceIds", "assumptions", "vetted", "historyKeys", "variants", "eventContext", "outcomes", "planningRequired") if key in item}
                        if discovery is not None else {})}
                    for item in candidates
                ],
            }

        def do_GET(self):
            target = urlsplit(self.path)
            path = target.path
            if path == "/api/v1/portfolio" and (discovery is not None or getattr(client, "receipt_key", None)):
                try:
                    holdings = _demo_holdings(_read_portfolio_bytes(portfolio_path))
                    if holdings is None:
                        return self._error(404, "portfolio_not_available")
                    return self._send(200, _encode(holdings))
                except (OSError, ValueError, KeyError, TypeError, ArithmeticError, RecursionError):
                    return self._error(503, "portfolio_not_available")
            if path.startswith("/api/v1/reports/"):
                run_id = path.removeprefix("/api/v1/reports/")
                receipt_headers = self.headers.get_all("X-Report-Receipt", [])
                if (client is None or not _valid_run_id(run_id) or len(receipt_headers) != 1
                        or not hasattr(client, "saved")):
                    return self._error(404, "report_not_found")
                try:
                    digest = hashlib.sha256(_read_portfolio_bytes(portfolio_path)).digest()
                    body = _encode(client.saved(run_id, digest, receipt_headers[0]))
                except AgentRejected as exc:
                    return self._error(exc.status, exc.code)
                except (OSError, ValueError):
                    return self._error(503, "report_unavailable")
                return self._send(200, body)
            if path != "/api/v1/scenarios":
                return self._error(404, "not_found")
            try:
                refresh = _refresh_query(target.query) if target.query and discovery is not None else None
            except ValueError:
                return self._error(400, "invalid_request")
            try:
                body = _encode(self._catalog(refresh))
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
                if not isinstance(request, dict) or set(request) not in (
                        {"portfolioSnapshotId", "scenarioId"}, {"portfolioSnapshotId", "description"}):
                    raise ValueError("expected portfolio ID and exactly one scenario input")
                if not all(isinstance(value, str) and value == value.strip() and value.encode("utf-8")
                           and 0 < len(value) <= (1000 if key == "description" else 128)
                           for key, value in request.items()):
                    raise ValueError("invalid scenario input")
            except (OSError, ValueError, RecursionError):
                return self._error(400, "invalid_request")
            portfolio = request["portfolioSnapshotId"]
            scenario, description = request.get("scenarioId", ""), request.get("description", "")
            if description and discovery is None:
                return self._error(422, "custom_template_unavailable")
            if client is None:
                return self._error(503, "data_unavailable")
            if discovery is None:
                try:
                    catalog = self._catalog()
                except (OSError, ValueError, RecursionError):
                    return self._error(503, "scenario_catalog_unavailable")
                if portfolio != catalog["portfolioSnapshotId"]:
                    return self._error(409, "unknown_portfolio")
                candidate = next((item for item in catalog["candidates"] if item["id"] == scenario), None)
                if candidate is None:
                    return self._error(422, "unsupported_scenario")
                if not candidate["available"]:
                    return self._error(503, "data_unavailable")
            # Resolve only the server-issued selection; never regenerate or trust a client-authored hypothesis.
            try:
                digest = hashlib.sha256(_read_portfolio_bytes(portfolio_path)).digest()
            except (OSError, ValueError):
                return self._error(503, "data_unavailable")
            try:
                options = {"description": description} if description else {}
                if scenario and discovery is not None:
                    options["recommendation"] = discovery.selected_recommendation(portfolio, digest, scenario)
                body = _encode(client.run(scenario, portfolio, digest, **options))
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
        from contextlib import ExitStack

        with ExitStack() as stack:
            channel = stack.enter_context(grpc.insecure_channel(os.getenv("DISCOVERY_RPC_TARGET", "scenario-discovery-rpc:50056")))
            token = os.getenv("SCENARIO_AGENT_GATEWAY_TOKEN")
            client = None
            if token:
                agent_channel = stack.enter_context(grpc.insecure_channel(os.getenv("SCENARIO_AGENT_TARGET", "scenario-agent:50053")))
                runner = None
                if target := os.getenv("SIMULATION_GATEWAY_TARGET"):
                    runner = stack.enter_context(grpc.insecure_channel(target))
                client = ScenarioClient(agent_channel, token, runner_channel=runner,
                                        runner_token=os.getenv("SIMULATION_GATEWAY_TOKEN"))
            if os.getenv("PORTFOLIO_RPC_TARGET"):
                from portfolio_client import PortfolioClient

                portfolio_channel = stack.enter_context(grpc.insecure_channel(os.environ["PORTFOLIO_RPC_TARGET"]))
                portfolio = PortfolioClient(portfolio_channel, os.environ["PORTFOLIO_RPC_TOKEN"])
            else:
                portfolio = Path(os.environ["DISCOVERY_PORTFOLIO_PATH"])
            discovery = DiscoveryClient(channel, os.environ["DISCOVERY_RPC_TOKEN"], portfolio, client)
            with ThreadingHTTPServer((address, port), handler_for(
                    client, None, discovery, portfolio_path=discovery.portfolio_path)) as server:
                server.serve_forever()
        return

    from contextlib import ExitStack

    with ExitStack() as stack:
        channel = stack.enter_context(grpc.insecure_channel(os.environ.get("SCENARIO_AGENT_TARGET", "scenario-agent:50053")))
        target = os.getenv("SIMULATION_GATEWAY_TARGET")
        runner = stack.enter_context(grpc.insecure_channel(target)) if target else None
        client = ScenarioClient(channel, os.environ["SCENARIO_AGENT_GATEWAY_TOKEN"], runner_channel=runner,
                                runner_token=os.getenv("SIMULATION_GATEWAY_TOKEN"))
        handler = handler_for(client, Path(os.environ["SCENARIO_CATALOG_PATH"]),
                              portfolio_path=Path(os.environ["DISCOVERY_PORTFOLIO_PATH"]))
        with ThreadingHTTPServer((address, port), handler) as server:
            server.serve_forever()


if __name__ == "__main__":
    main()
