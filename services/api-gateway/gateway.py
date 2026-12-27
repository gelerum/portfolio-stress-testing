"""HTTP entry point. In agent mode, Gateway does not run simulations."""

import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
from collections import OrderedDict
from concurrent.futures import Future
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from math import fsum, isclose, isfinite
from pathlib import Path
from threading import Lock, Thread
from time import monotonic
from urllib.parse import urlsplit
from uuid import UUID, uuid4

LOG = logging.getLogger(__name__)


class AgentUnavailable(Exception):
    pass


class AgentRejected(Exception):
    def __init__(self, status, code, detail=None):
        self.status = status
        self.code = code
        self.detail = detail


def _add_run_guidance(payload):
    code, state = payload.get("code"), payload.get("state")
    kind = None
    if code == "planning_gap":
        match = re.fullmatch(r"\[(missing_parameter|ambiguous_instrument|awaiting_module_admission)\] (.+)",
                             payload.get("detail", ""))
        if match:
            kind, payload["detail"] = match.groups()
    elif code == "custom_needs_parameters":
        kind = "missing_parameter"
    elif code == "market_data_recovery_pending":
        if state in ("queued", "preparing", "executing"):
            kind = "searching_data"
        elif state == "failed":
            kind = "data_search_exhausted"
        else:
            kind = "retry_data_later"
    if kind:
        payload["guidance"] = {"kind": kind}
    return payload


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
    from google.protobuf.json_format import MessageToDict

    if response.scenario_id != scenario_id or not response.HasField("coverage"):
        raise ValueError("incomplete scenario report")
    if sum(response.HasField(field) for field in
           ("gas_capacity", "stated_transfers", "tanker_flow", "tanker_sensitivity", "issuer_interest", "fixed_base_cost",
            "scoped_quantity", "cohort_sensitivity", "conditional_metric")) > 1:
        raise ValueError("conflicting report scopes")
    if response.HasField("conditional_metric"):
        metric = response.conditional_metric
        data = MessageToDict(metric, always_print_fields_with_no_presence=True)
        axis, values = {
            "BANK_CAPITAL_BUFFER": ([25, 50, 100], [-.25, -.5, -1]),
            "LNG_REPLACEMENT_MARGIN": ([2500, 5000, 7500, 10000], [25, 50, 75, 100]),
            "BRENT_PRICE_INDEX": ([-1000, -500, 500, 1000], [90, 95, 105, 110]),
            "CONTRACT_PAYMENT": ([5000, 7500, 10000], [50, 75, 100]),
        }.get(data.get("channel"), ([], []))
        if (not axis or [p.input_bps for p in metric.points] != axis or [p.value for p in metric.points] != values
                or metric.parameter_basis != "agent_illustrative" or not metric.input_label or not metric.output_label
                or response.series or response.positions or response.coverage.ByteSize()
                or response.HasField("worst") or response.HasField("decision") or not response.HasField("passport")):
            raise ValueError("invalid saved conditional metric")
        return {
            "scenarioId": scenario_id, "runId": response.run_id, "title": response.title,
            "source": response.source, "limitations": list(response.limitations), "series": [], "positions": [],
            "coverage": {"modeledPositions": 0, "totalPositions": 0, "comparisonDates": 0},
            "passport": MessageToDict(response.passport, always_print_fields_with_no_presence=True),
            "conditionalMetric": data,
        }
    if response.HasField("cohort_sensitivity"):
        cohort = response.cohort_sensitivity
        data = MessageToDict(cohort)
        rates = [1, 3, 5] if data.get("channel") == "ELECTRONICS_TARIFF_SAVINGS" else [20, 50, 80]
        if (not isinstance(data.get("channel"), str) or cohort.grid_version != "trade_cohort_v1"
                or cohort.parameter_basis != "agent_illustrative"
                or not all(0 < len(s) <= 300 and s.isprintable() for s in (cohort.denominator, cohort.first_axis, cohort.second_axis))
                or [(p.cohort_share_pct, p.within_cohort_pct, p.effect_bps_of_base) for p in cohort.points]
                    != [(a, b, a * b) for a in (25, 50, 75) for b in rates]
                or response.series or response.positions or response.coverage.ByteSize()
                or response.HasField("worst") or response.HasField("decision") or not response.HasField("passport")):
            raise ValueError("invalid saved trading cohort report")
        return {
            "scenarioId": scenario_id, "runId": response.run_id, "title": response.title,
            "source": response.source, "limitations": list(response.limitations), "series": [], "positions": [],
            "coverage": {"modeledPositions": 0, "totalPositions": 0, "comparisonDates": 0},
            "passport": MessageToDict(response.passport, always_print_fields_with_no_presence=True),
            "cohortSensitivity": data,
        }
    if response.HasField("scoped_quantity"):
        quantity = response.scoped_quantity
        data = MessageToDict(quantity)
        axis = [point.restricted_pct for point in quantity.points]
        horizon = {"BOSPORUS_OIL_TANKER_FLOW": (3, "", ""), "PANAMA_CONTRACT_RETURN_ELIGIBILITY": (3, "", ""),
                   "EU_RUSSIAN_LNG_CONTRACT_ELIGIBILITY": (0, "end_of_next_winter", ""),
                   "OPEC_PLUS_QUOTA_REDUCTION": (0, "", "one_month_after_relief")}.get(data.get("channel"))
        if ((quantity.months, quantity.relative_end, quantity.relative_start) != horizon
                or quantity.parameter_basis != "agent_illustrative"
                or not 2 <= len(axis) <= 5 or axis != sorted(set(axis)) or not 0 < axis[0] <= axis[-1] < 100
                or any(p.not_restricted_by_this_measure_pct != 100 - p.restricted_pct for p in quantity.points)
                or response.series or response.positions or response.coverage.ByteSize()
                or response.HasField("worst") or response.HasField("decision") or not response.HasField("passport")):
            raise ValueError("invalid saved scoped quantity report")
        return {
            "scenarioId": scenario_id, "runId": response.run_id, "title": response.title,
            "source": response.source, "limitations": list(response.limitations), "series": [], "positions": [],
            "coverage": {"modeledPositions": 0, "totalPositions": 0, "comparisonDates": 0},
            "passport": MessageToDict(response.passport, always_print_fields_with_no_presence=True),
            "scopedQuantity": data,
        }
    if response.HasField("fixed_base_cost"):
        cost = response.fixed_base_cost
        bps = [p.rate_decrease_bps for p in cost.points]
        if (cost.channel != "gulf_marine_insurance" or cost.parameter_basis != "agent_illustrative"
                or not 0 < cost.exposure_units <= 1_000_000_000 or not 2 <= len(bps) <= 5
                or bps != sorted(set(bps)) or not 0 < bps[0] <= bps[-1] <= 10_000
                or any(p.savings_units != cost.exposure_units * p.rate_decrease_bps / 10_000 for p in cost.points)
                or response.series or response.positions or response.coverage.ByteSize()
                or response.HasField("worst") or response.HasField("decision") or not response.HasField("passport")):
            raise ValueError("invalid saved fixed-base cost report")
        return {
            "scenarioId": scenario_id, "runId": response.run_id, "title": response.title,
            "source": response.source, "limitations": list(response.limitations), "series": [], "positions": [],
            "coverage": {"modeledPositions": 0, "totalPositions": 0, "comparisonDates": 0},
            "passport": MessageToDict(response.passport, always_print_fields_with_no_presence=True),
            "fixedBaseCost": MessageToDict(cost),
        }
    if response.HasField("tanker_sensitivity"):
        sweep = response.tanker_sensitivity
        axes = (sweep.affected_pct, sweep.cancelled_within_affected_pct)
        if (sweep.months != 1 or sweep.parameter_basis != "agent_illustrative"
                or not all(2 <= len(axis) <= 5 and list(axis) == sorted(set(axis)) and axis[-1] <= 100 for axis in axes)
                or [(p.affected_pct, p.cancelled_within_affected_pct, p.lost_bps_of_baseline) for p in sweep.points]
                    != [(a, c, a * c) for a in axes[0] for c in axes[1]]
                or response.series or response.positions or response.coverage.ByteSize()
                or response.HasField("worst") or response.HasField("decision") or not response.HasField("passport")):
            raise ValueError("invalid saved tanker sensitivity report")
        return {
            "scenarioId": scenario_id, "runId": response.run_id, "title": response.title,
            "source": response.source, "limitations": list(response.limitations), "series": [], "positions": [],
            "coverage": {"modeledPositions": 0, "totalPositions": 0, "comparisonDates": 0},
            "passport": MessageToDict(response.passport, always_print_fields_with_no_presence=True),
            "tankerSensitivity": MessageToDict(sweep, always_print_fields_with_no_presence=True),
        }
    if response.HasField("gas_capacity"):
        gas = response.gas_capacity
        if (len(gas.reference.editions) != 2 or len(gas.volume_bcm) != 2 or gas.months != 6
                or gas.utilization != 0.5 or response.series or response.positions or response.coverage.ByteSize()
                or any(response.HasField(field) for field in ("stated_transfers", "tanker_flow", "issuer_interest",
                                                              "worst", "decision")) or not response.HasField("passport")):
            raise ValueError("invalid saved gas capacity report")
        return {
            "scenarioId": scenario_id, "runId": response.run_id, "title": response.title,
            "source": response.source, "limitations": list(response.limitations), "series": [], "positions": [],
            "coverage": {"modeledPositions": 0, "totalPositions": 0, "comparisonDates": 0},
            "passport": MessageToDict(response.passport, always_print_fields_with_no_presence=True),
            "gasCapacity": MessageToDict(gas),
        }
    if response.HasField("stated_transfers"):
        scope = response.stated_transfers
        if (scope.window_days != 7 or not scope.HasField("completed_transfers")
                or scope.completed_transfers != 0 or response.series or response.positions
                or response.HasField("tanker_flow") or response.HasField("decision") or response.HasField("worst")
                or response.HasField("issuer_interest") or response.coverage.ByteSize()
                or not response.HasField("passport")):
            raise ValueError("invalid saved stated transfer report")
        return {
            "scenarioId": scenario_id, "runId": response.run_id, "title": response.title,
            "source": response.source, "limitations": list(response.limitations), "series": [], "positions": [],
            "coverage": {"modeledPositions": 0, "totalPositions": 0, "comparisonDates": 0},
            "passport": MessageToDict(response.passport, always_print_fields_with_no_presence=True),
            "statedTransfers": {"windowDays": scope.window_days, "completedTransfers": scope.completed_transfers},
        }
    if response.HasField("tanker_flow"):
        flow = response.tanker_flow
        if (not flow.days or not flow.HasField("scope") or response.series or response.positions
                or response.HasField("worst") or response.HasField("decision") or response.HasField("issuer_interest")
                or response.coverage.modeled_positions or response.coverage.comparison_dates != len(flow.days)
                or not response.HasField("passport")):
            raise ValueError("invalid saved tanker report")
        if (len(flow.days) > 31 or any(not 0 <= day.retained_mbd <= day.baseline_mbd <= 10_000 for day in flow.days)
                or not isfinite(flow.lost_million_bbl) or flow.lost_million_bbl < 0
                or not isclose(flow.lost_million_bbl, fsum(day.baseline_mbd - day.retained_mbd for day in flow.days),
                               rel_tol=1e-12, abs_tol=0)):
            raise ValueError("saved tanker total does not reconcile with daily rows")
        return {
            "scenarioId": scenario_id, "runId": response.run_id, "title": response.title,
            "startDate": flow.days[0].date, "endDate": flow.days[-1].date, "source": response.source,
            "limitations": list(response.limitations), "positions": [], "series": [],
            "coverage": MessageToDict(response.coverage, always_print_fields_with_no_presence=True),
            "passport": MessageToDict(response.passport, always_print_fields_with_no_presence=True),
            "tankerFlow": MessageToDict(flow, always_print_fields_with_no_presence=True),
        }
    if not response.series:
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
            **({'endBaseValueShare': response.coverage.end_base_value_share}
               if response.coverage.HasField('end_base_value_share') else {}),
        },
        "source": response.source,
        "limitations": list(response.limitations),
    }
    for field in ("decision", "passport", "issuer_interest"):
        if response.HasField(field):
            payload["issuerInterest" if field == "issuer_interest" else field] = MessageToDict(
                getattr(response, field), always_print_fields_with_no_presence=True)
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

    def _status(self, response, run_id, digest):
        if response.run_id != run_id or response.state not in {
            'queued', 'preparing', 'executing', 'complete', 'partial', 'blocked', 'failed',
        }:
            raise ValueError('unexpected run status')
        payload = {'runId': run_id, 'state': response.state, 'lane': response.lane, 'attempt': response.attempt,
                   'reportReceipt': self._receipt(run_id, digest)}
        if response.code:
            payload['code'] = response.code
        if response.detail:
            payload['detail'] = response.detail
        return _add_run_guidance(payload)

    def submit(self, key, scenario, portfolio, digest, *, description='', recommendation=b'', end_date=''):
        run_id = str(UUID(bytes=hmac.digest(self.receipt_key, b'run-id-v1:' + key.encode('ascii'),
                                           'sha256')[:16], version=4))
        selection = self.pb.RunScenarioRequest(scenario_id=scenario, portfolio_snapshot_id=portfolio,
            portfolio_sha256=digest, custom_description=description, recommendation_json=recommendation, end_date=end_date)
        try:
            response = self.runner.SubmitRun(self.pb.SubmitRunRequest(idempotency_key=run_id, selection=selection),
                                             metadata=self.run_metadata, timeout=5)
        except self.grpc.RpcError as exc:
            if exc.code() == self.grpc.StatusCode.NOT_FOUND:
                raise AgentRejected(409, 'recommendation_expired') from None
            if exc.code() == self.grpc.StatusCode.ALREADY_EXISTS:
                raise AgentRejected(409, 'run_key_conflict') from None
            if exc.code() == self.grpc.StatusCode.INVALID_ARGUMENT:
                if exc.details() == 'scenario_horizon_unavailable':
                    raise AgentRejected(422, 'scenario_horizon_unavailable') from None
                raise AgentRejected(400, 'invalid_request') from None
            raise AgentRejected(503, 'scenario_agent_unavailable') from None
        return self._status(response, run_id, digest)

    def run_status(self, run_id, digest, receipt):
        if (self.receipt_key is None or not re.fullmatch(r'[0-9a-f]{64}', receipt)
                or not hmac.compare_digest(receipt, self._receipt(run_id, digest))):
            raise AgentRejected(404, 'run_not_found')
        try:
            response = self.runner.GetRun(self.pb.SavedReportRequest(run_id=run_id, portfolio_sha256=digest),
                                          metadata=self.run_metadata, timeout=5)
        except self.grpc.RpcError as exc:
            if exc.code() == self.grpc.StatusCode.NOT_FOUND:
                raise AgentRejected(404, 'run_not_found') from None
            raise AgentRejected(503, 'report_unavailable') from None
        return self._status(response, run_id, digest)

    def supported(self, portfolio_snapshot_id, portfolio_sha256, *, prepared_only=False):
        try:
            response = self.stub.ListSupported(self.pb.SupportedRequest(
                portfolio_snapshot_id=portfolio_snapshot_id, portfolio_sha256=portfolio_sha256,
                prepared_only=prepared_only), metadata=self.metadata, timeout=3)
        except self.grpc.RpcError as error:
            LOG.warning("Scenario eligibility unavailable: %s", error.code().name)
            return {}
        return {item.scenario_id: {"id": item.scenario_id, "title": item.title, "reason": item.description,
                                  "endDate": item.end_date, "kind": item.kind, "available": item.available,
                                  "sourceIds": list(item.source_ids), "assumptions": list(item.assumptions),
                                  "vetted": True, "limitedPortfolioCoverage": item.limited_portfolio_coverage,
                                  **({'selectableEndDates': list(item.selectable_end_dates)} if item.selectable_end_dates else {}),
                                  **({"variantGroup": item.variant_group, "groupTitle": item.group_title,
                                      "groupDescription": item.group_description, "variantLabel": item.variant_label}
                                     if item.variant_group else {})} for item in response.scenarios
                if not prepared_only or item.prepared}

    def run(self, scenario_id, portfolio_snapshot_id, portfolio_sha256, *, description="", recommendation=b"", end_date=""):
        grpc = self.grpc
        try:
            response = self.runner.RunScenario(
                self.pb.RunScenarioRequest(
                    scenario_id=scenario_id, portfolio_snapshot_id=portfolio_snapshot_id,
                    portfolio_sha256=portfolio_sha256, custom_description=description,
                    recommendation_json=recommendation, end_date=end_date,
                ),
                timeout=590,
                metadata=self.run_metadata,
            )
        except grpc.RpcError as exc:
            status = exc.code()
            if status == grpc.StatusCode.INVALID_ARGUMENT and exc.details() == 'scenario_horizon_unavailable':
                raise AgentRejected(422, 'scenario_horizon_unavailable') from None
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
                detail = (exc.details() or "").removeprefix("planning_gap:")
                if (exc.details() or "").startswith("planning_gap:") and 0 < len(detail) <= 1500 and detail.isprintable():
                    raise AgentRejected(422, "planning_gap", detail) from None
                if exc.details() in ("module_review_failed", "recommendation_plan_unavailable"):
                    raise AgentRejected(422, exc.details()) from None
                raise AgentRejected(503, "data_unavailable") from None
            if status == grpc.StatusCode.DEADLINE_EXCEEDED:
                raise AgentRejected(504, "scenario_agent_timeout") from None
            if status == grpc.StatusCode.UNAVAILABLE:
                if exc.details() == "market_data_recovery_pending":
                    raise AgentRejected(503, "market_data_recovery_pending") from None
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


def _refresh_filters(portfolio, hidden):
    if (not isinstance(portfolio, str) or not 1 <= len(portfolio) <= 128
            or not isinstance(hidden, list) or len(hidden) > 128
            or not all(isinstance(key, str) and re.fullmatch(r"[0-9a-f]{24}", key) for key in hidden)):
        raise ValueError("invalid scenario refresh request")
    return portfolio, frozenset(hidden)


class CatalogRefreshes:
    """One background search per gateway, with bounded, short-lived results."""

    def __init__(self):
        self._lock = Lock()
        self._active = None
        self._jobs = OrderedDict()

    def _prune(self):
        # Completed jobs are inserted in expiry order; the active job is separate.
        while self._jobs and (len(self._jobs) > 32 or next(iter(self._jobs.values()))[0] <= monotonic()):
            self._jobs.popitem(last=False)

    def start(self, refresh, refresh_catalog):
        with self._lock:
            if self._active:
                job_id, filters = self._active
                if filters == refresh:
                    return job_id
                raise AgentRejected(429, 'scenario_refresh_busy')
            job_id = uuid4().hex
            self._active = job_id, refresh
            try:
                Thread(target=self._run, args=(job_id, refresh, refresh_catalog), daemon=True).start()
            except RuntimeError:
                self._active = None
                raise AgentRejected(503, 'scenario_catalog_unavailable') from None
            return job_id

    def _run(self, job_id, refresh, refresh_catalog):
        result = {'state': 'failed', 'code': 'scenario_catalog_unavailable'}
        try:
            updated = refresh_catalog(*(refresh or ()))
            result = {'state': 'completed' if updated else 'unchanged'}
        except AgentRejected as exc:
            result = {'state': 'failed', 'code': exc.code}
        except Exception:
            LOG.exception('Background scenario catalog refresh failed')
        finally:
            with self._lock:
                self._jobs[job_id] = (monotonic() + 3600, result)
                self._prune()
                self._active = None

    def status(self, job_id):
        with self._lock:
            if self._active and self._active[0] == job_id:
                return {'state': 'running'}
            self._prune()
            job = self._jobs.get(job_id)
            return job[1] if job else None


class DiscoveryClient:
    def __init__(self, channel, token, portfolio_path, scenario_client=None, issued_db=None):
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
        self._issued_db = issued_db
        self._catalogs = {}
        self._catalog_lock = Lock()
        if issued_db:
            with closing(sqlite3.connect(issued_db)) as db, db:
                db.execute('''CREATE TABLE IF NOT EXISTS issued_recommendations (
                    id TEXT PRIMARY KEY, portfolio_id TEXT NOT NULL,
                    portfolio_sha256 BLOB NOT NULL, payload BLOB NOT NULL
                )''')
                db.execute('''CREATE TABLE IF NOT EXISTS current_scenario_catalogs (
                    revision TEXT PRIMARY KEY, payload BLOB NOT NULL
                )''')

    def _load_current(self, revision):
        if self._issued_db:
            with closing(sqlite3.connect(self._issued_db)) as db:
                row = db.execute('SELECT payload FROM current_scenario_catalogs WHERE revision = ?',
                                 (revision,)).fetchone()
            return json.loads(row[0]) if row else None
        with self._catalog_lock:
            return self._catalogs.get(revision)

    def _save_current(self, revision, catalog, history, *, initial=False):
        # Publish the entire list and its exclusions together; a slow initial read cannot overwrite a refresh.
        record = {'catalog': catalog, 'history': sorted(history)}
        if self._issued_db:
            with closing(sqlite3.connect(self._issued_db)) as db, db:
                db.execute('INSERT INTO current_scenario_catalogs VALUES (?, ?) ON CONFLICT(revision) '
                           + ('DO NOTHING' if initial else 'DO UPDATE SET payload = excluded.payload'),
                           (revision, _encode(record)))
        else:
            with self._catalog_lock:
                if not initial or revision not in self._catalogs:
                    self._catalogs[revision] = record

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
                                               metadata=self.metadata, timeout=1200)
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
        if self._issued_db:
            with closing(sqlite3.connect(self._issued_db)) as db, db:
                db.execute('INSERT OR IGNORE INTO issued_recommendations VALUES (?, ?, ?, ?)',
                           (ident, *ownership, payload))
            return
        with self._issued_lock:
            self._issued[ident] = (ownership, payload, monotonic() + 3600)
            self._issued.move_to_end(ident)
            if len(self._issued) > 1024:
                self._issued.popitem(last=False)

    def selected_recommendation(self, portfolio_id, digest, ident):
        if self._issued_db:
            with closing(sqlite3.connect(self._issued_db)) as db:
                row = db.execute('SELECT payload FROM issued_recommendations '
                                 'WHERE id = ? AND portfolio_id = ? AND portfolio_sha256 = ?',
                                 (ident, portfolio_id, digest)).fetchone()
            if row:
                return row[0]
        else:
            with self._issued_lock:
                issued = self._issued.get(ident)
                if issued and issued[0] == (portfolio_id, digest) and monotonic() < issued[2]:
                    return issued[1]
        raise AgentRejected(422, "recommendation_expired")

    def _prepared_ticket(self, portfolio_id, digest, scenario_id):
        data = _encode([portfolio_id, digest.hex(), scenario_id])
        return hmac.digest(self.scenario_client.receipt_key, b'prepared-selection-v1:' + data, 'sha256').hex()

    def check_prepared_ticket(self, portfolio_id, digest, scenario_id, ticket):
        if scenario_id.startswith('rec-') or not hmac.compare_digest(
                ticket, self._prepared_ticket(portfolio_id, digest, scenario_id)):
            raise AgentRejected(409, 'recommendation_expired')

    def _snapshot(self):
        raw = _read_portfolio_bytes(self.portfolio_path)
        portfolio = json.loads(raw, object_pairs_hook=_unique_object)
        if (not isinstance(portfolio, dict) or not isinstance(portfolio.get("portfolio_snapshot_id"), str)
                or not portfolio["portfolio_snapshot_id"] or not isinstance(portfolio.get("positions"), list)
                or not isinstance(portfolio.get("as_of"), str)):
            raise ValueError("Invalid configured portfolio")
        return raw, portfolio, hashlib.sha256(raw).digest()

    def _catalog_revision(self, portfolio, digest):
        if self.scenario_client is not None and self.scenario_client.receipt_key is not None:
            return self._prepared_ticket(portfolio['portfolio_snapshot_id'], digest, '')
        return digest.hex()

    def current_catalog(self):
        raw, portfolio, digest = self._snapshot()
        current = self._current(raw, portfolio, digest)['catalog']
        # Overlay the fixed menu at read time. Cached recommendations and their
        # deduplication history must not own these cards or their launch tickets.
        portfolio_id = portfolio['portfolio_snapshot_id']
        if portfolio_id not in {'demo-diversified-a7c0c2058a36372fed2d9366',
                                'demo-diversified-31e93eeb2fffc970c4675ffb'} or portfolio.get('synthetic_holdings') is not True:
            return current
        client = self.scenario_client
        prepared = client.supported(portfolio_id, digest, prepared_only=True) if client and client.receipt_key else {}
        pinned = []
        for ident, title, rationale, blocked, requires_approval in (
            ('demo-diversified-sber-down-7', 'Акции Сбера дешевеют на 7%',
             'Множитель цены SBER — 0,93. Остальные котировки не меняются.',
             'Для запуска нужен допущенный модуль переоценки SBER.', True),
            ('demo-diversified-brent-cut-10-week', 'Мировое предложение нефти падает на 10%',
             'Шок предложения −10%. Реакцию Brent и чувствительных позиций рассчитывает модель.',
             'Подготовленный расчёт временно недоступен на этом снимке.', False),
            ('demo-diversified-ydex-up-8', 'Акции Яндекса дорожают на 8%',
             'Множитель цены YDEX — 1,08. Остальные котировки не меняются.',
             'Подготовленный расчёт временно недоступен на этом снимке.', False),
            ('demo-diversified-t-nlmk-down', 'Акции Т-Технологий дешевеют на 5%, НЛМК — на 10%',
             'Множители T и NLMK — 0,95 и 0,90 одновременно. Остальные котировки не меняются.',
             'Подготовленный расчёт временно недоступен на этом снимке.', False),
        ):
            candidate = prepared.get(ident)
            if candidate and candidate['available']:
                fields = {key: candidate[key] for key in ('endDate', 'sourceIds', 'assumptions', 'limitedPortfolioCoverage')
                          if key in candidate}
                launch = {**fields, 'available': True, 'vetted': True,
                          'preparedTicket': self._prepared_ticket(portfolio_id, digest, ident)}
            else:
                launch = {'available': False, 'endDate': 'не задан', 'pendingApproval': requires_approval}
            pinned.append({'id': ident, 'kind': 'portfolio', 'title': title,
                           'reason': rationale if launch['available'] else f'{rationale} {blocked}',
                           'pinned': True, **launch})
        fixed_ids = {row['id'] for row in pinned} | {'group-brent-supply', 'demo-diversified-brent-cut-10'}
        return {**current, 'candidates': pinned + [row for row in current['candidates'] if row['id'] not in fixed_ids]}

    def _current(self, raw, portfolio, digest):
        revision = self._catalog_revision(portfolio, digest)
        current = self._load_current(revision)
        if current is None:
            catalog = self._build_catalog(raw, portfolio, digest, prepared_only=True, use_starter=True)
            history = {key for card in catalog['candidates'] for key in card['historyKeys']}
            self._save_current(revision, catalog, history, initial=True)
            current = self._load_current(revision)
        return current

    def refresh_catalog(self, portfolio_filter=None, excluded=()):
        raw, portfolio, digest = self._snapshot()
        portfolio_id = portfolio['portfolio_snapshot_id']
        if portfolio_filter is not None and portfolio_filter != portfolio_id:
            raise AgentRejected(409, 'unknown_portfolio')
        history = set(self._current(raw, portfolio, digest)['history']) | set(excluded)
        catalog = self._build_catalog(raw, portfolio, digest, excluded=history)
        if catalog['recommendationsUnavailable']:
            raise AgentRejected(503, 'scenario_catalog_unavailable')
        if not catalog['candidates']:
            return False
        if self._snapshot()[2] != digest:
            raise AgentRejected(409, 'unknown_portfolio')
        history.update(key for card in catalog['candidates'] for key in card['historyKeys'])
        self._save_current(self._catalog_revision(portfolio, digest), catalog, history)
        return True

    def catalog(self, portfolio_filter=None, excluded=(), *, prepared_only=False):
        raw, portfolio, digest = self._snapshot()
        return self._build_catalog(raw, portfolio, digest, prepared_only=prepared_only,
                                   excluded=excluded if portfolio_filter == portfolio['portfolio_snapshot_id'] else ())

    def _build_catalog(self, raw, portfolio, digest, *, excluded=(), prepared_only=False, use_starter=False):
        started = monotonic()
        valuation_date = datetime.fromisoformat(portfolio['as_of']).date().isoformat()
        portfolio_id = portfolio['portfolio_snapshot_id']
        response = None if prepared_only else self._recommend(raw, digest, portfolio_id)
        kinds = {self.pb.Recommendation.PORTFOLIO: "portfolio", self.pb.Recommendation.GLOBAL: "global"}
        can_launch = self.scenario_client is not None and self.scenario_client.receipt_key is not None
        seen = set(excluded)
        candidates = []
        if prepared_only and can_launch:
            for ident, item in self.scenario_client.supported(portfolio_id, digest, prepared_only=True).items():
                # rec-* entries require the exact Discovery payload; ListSupported does not carry it.
                if ident.startswith('rec-') or not item['available']:
                    continue
                candidates.append({**item, 'preparedTicket': self._prepared_ticket(portfolio_id, digest, ident)})
            candidates = _group_prepared_variants(candidates)
        if use_starter:
            for card in candidates:
                card['historyKeys'] = _history_keys(card)
            if not candidates:
                # Explicit what-if inputs, not news or an estimate of actual market moves.
                response = self.pb.RecommendResponse(portfolio_snapshot_id=portfolio_id)
                response.recommendations.add(
                    id='starter-equity-down', kind=self.pb.Recommendation.PORTFOLIO,
                    title='Акции портфеля дешевеют на 10%',
                    description='Что будет со стоимостью портфеля, если цены всех входящих в него акций снизятся на 10%, '
                                'а цены остальных инструментов не изменятся?',
                    source_ids=['gateway:starter-equity-down'], assumptions=['Условный стресс-тест, не прогноз.'],
                )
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
        LOG.info('Scenario catalog mode=%s elapsed_ms=%d candidates=%d unavailable=%s',
                 'prepared' if prepared_only else 'fresh', int((monotonic() - started) * 1000),
                 len(candidates), not prepared_only and response is None)
        label = "Учебный портфель" if portfolio.get("synthetic_holdings") is True else self.portfolio_path.stem
        return {"portfolioSnapshotId": portfolio_id, "portfolioLabel": label,
                "positionCount": len(portfolio["positions"]), "valuationDate": valuation_date,
                "hasUnmodeledBonds": portfolio.get("synthetic_holdings") is True and any(
                    row.get("instrument_type") == "bond" for row in portfolio["positions"]),
                "demoTickers": [row["ticker"] for row in portfolio["positions"] if isinstance(row, dict)
                                and isinstance(row.get("ticker"), str)][:8]
                if portfolio.get("synthetic_holdings") is True else [],
                "candidates": candidates,
                **({'portfolioRevision': self._prepared_ticket(portfolio_id, digest, '')} if can_launch else {}),
                "recommendationsUnavailable": not prepared_only and response is None,
                "customScenarioSupported": can_launch}


def _group_prepared_variants(candidates):
    groups = {}
    for item in candidates:
        if group := item.get('variantGroup'):
            groups.setdefault(group, []).append(item)
    replacements, members = {}, set()
    ids = {item['id'] for item in candidates}
    group_fields = ('groupTitle', 'groupDescription', 'endDate', 'kind')
    for group, items in groups.items():
        first = items[0]
        group_id = f'group-{group}'
        labels = [item.get('variantLabel') for item in items]
        if (group_id in ids or not 4 <= len(items) <= 6 or not all(labels)
                or len(set(labels)) != len(labels) or not first.get('groupTitle') or not first.get('groupDescription')
                or any(item.get(key) != first.get(key) for item in items for key in group_fields)):
            continue
        shared = [text for text in first.get('assumptions', [])
                  if all(text in item.get('assumptions', []) for item in items)]
        replacements[first['id']] = {
            'id': group_id, 'title': first['groupTitle'], 'reason': first['groupDescription'],
            'endDate': first['endDate'], 'kind': first.get('kind'), 'available': True, 'vetted': True,
            'limitedPortfolioCoverage': any(item.get('limitedPortfolioCoverage') for item in items),
            'assumptions': shared,
            'variants': [{key: item[key] for key in ('id', 'variantLabel', 'available', 'preparedTicket',
                                                    'sourceIds', 'assumptions') if key in item} for item in items],
        }
        members.update(item['id'] for item in items[1:])
    return [replacements.get(item['id'], item) for item in candidates if item['id'] not in members]


def handler_for(client, catalog_path, discovery=None, *, portfolio_path=None):
    if client is not None and portfolio_path is None:
        raise ValueError("Scenario Agent mode requires a local portfolio snapshot")

    refreshes = CatalogRefreshes() if discovery is not None else None
    refresh_path = '/api/v1/scenarios/refreshes'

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

        @staticmethod
        def _catalog(*, prepared_only=False):
            if discovery is not None:
                catalog = discovery.catalog(prepared_only=True) if prepared_only else discovery.current_catalog()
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
                **({'asyncRuns': True} if getattr(client, 'receipt_key', None) and hasattr(client, 'submit') else {}),
                **({"mode": "recommendations"} if discovery is not None else {}),
                **({'portfolioRevision': catalog['portfolioRevision']} if 'portfolioRevision' in catalog else {}),
                **({"recommendationsUnavailable": True} if catalog.get("recommendationsUnavailable") is True else {}),
                "candidates": [
                    {**{key: item[key] for key in (*candidate_fields, "available")},
                     **({"kind": item["kind"]} if item.get("kind") in ("portfolio", "global") else {}),
                     **({"instantaneous": True} if discovery is None and item.get("instantaneous") is True else {}),
                     **({'selectableEndDates': item['selectableEndDates']} if item.get('selectableEndDates') else {}),
                     **({"pendingApproval": True} if not item["available"] and item.get("pendingApproval") is True
                        and (discovery is None or item.get("pinned") is True) else {}),
                     **({key: item[key] for key in ("sourceIds", "assumptions", "vetted", "historyKeys", "variants",
                                                  "eventContext", "outcomes", "planningRequired", "limitedPortfolioCoverage",
                                                  "preparedTicket", "pinned")
                         if key in item} if discovery is not None else {})}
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
            if path.startswith('/api/v1/runs/'):
                run_id = path.removeprefix('/api/v1/runs/')
                receipts = self.headers.get_all('X-Report-Receipt', [])
                if not _valid_run_id(run_id) or len(receipts) != 1 or not hasattr(client, 'run_status'):
                    return self._error(404, 'run_not_found')
                try:
                    digest = hashlib.sha256(_read_portfolio_bytes(portfolio_path)).digest()
                    return self._send(200, _encode(client.run_status(run_id, digest, receipts[0])))
                except AgentRejected as exc:
                    return self._error(exc.status, exc.code)
                except (OSError, ValueError):
                    return self._error(503, 'report_unavailable')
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
            if refreshes is not None and path.startswith(refresh_path + '/'):
                job_id = path.removeprefix(refresh_path + '/')
                if target.query or not re.fullmatch(r'[0-9a-f]{32}', job_id):
                    return self._error(404, 'scenario_refresh_not_found')
                status = refreshes.status(job_id)
                if status is None:
                    return self._error(404, 'scenario_refresh_not_found')
                return self._send(200, _encode(status))
            prepared_only = path == '/api/v1/scenarios/prepared'
            if path != '/api/v1/scenarios' and (not prepared_only or discovery is None):
                return self._error(404, 'not_found')
            if discovery is not None and target.query:
                return self._error(400, 'invalid_request')
            try:
                body = _encode(self._catalog(prepared_only=prepared_only))
            except (OSError, ValueError, RecursionError, sqlite3.Error):
                return self._error(503, "scenario_catalog_unavailable")
            self._send(200, body)

        def _start_refresh(self):
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 8192 or self.headers.get_content_type() != 'application/json':
                    raise ValueError('invalid body')
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError('truncated body')
                request = json.loads(raw, object_pairs_hook=_unique_object)
                if not isinstance(request, dict) or set(request) not in (set(), {'portfolioSnapshotId', 'exclude'}):
                    raise ValueError('invalid refresh filters')
                refresh = _refresh_filters(request['portfolioSnapshotId'], request['exclude']) if request else None
            except (OSError, ValueError, RecursionError):
                return self._error(400, 'invalid_request')
            try:
                job_id = refreshes.start(refresh, discovery.refresh_catalog)
            except AgentRejected as exc:
                return self._error(exc.status, exc.code)
            self._send(202, _encode({'id': job_id}))

        def do_POST(self):
            target = urlsplit(self.path)
            if refreshes is not None and target.path == refresh_path:
                if target.query:
                    return self._error(400, 'invalid_request')
                return self._start_refresh()
            if target.path != "/api/v1/runs":
                return self._error(404, "not_found")
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 8192 or self.headers.get_content_type() != "application/json":
                    raise ValueError("invalid body")
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("truncated body")
                request = json.loads(raw, object_pairs_hook=_unique_object)
                if not isinstance(request, dict) or set(request) - {'endDate'} not in (
                        {"portfolioSnapshotId", "scenarioId"}, {"portfolioSnapshotId", "description"},
                        {"portfolioSnapshotId", "scenarioId", "preparedTicket"}):
                    raise ValueError("expected portfolio ID and exactly one scenario input")
                if not all(isinstance(value, str) and value == value.strip() and value.encode("utf-8")
                           and 0 < len(value) <= (1000 if key == "description" else 128)
                           for key, value in request.items()):
                    raise ValueError("invalid scenario input")
                end_date = request.get('endDate')
                if end_date is not None and (not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', end_date)
                        or date.fromisoformat(end_date).isoformat() != end_date):
                    raise ValueError('invalid end date')
            except (OSError, ValueError, RecursionError):
                return self._error(400, "invalid_request")
            portfolio = request["portfolioSnapshotId"]
            scenario, description = request.get("scenarioId", ""), request.get("description", "")
            ticket = request.get('preparedTicket')
            if end_date is not None and (description or scenario.startswith('rec-')):
                return self._error(422, 'scenario_horizon_unavailable')
            if ticket is not None and (discovery is None or not re.fullmatch(r'[0-9a-f]{64}', ticket)):
                return self._error(400, 'invalid_request')
            if description and discovery is None:
                return self._error(422, "custom_template_unavailable")
            if client is None:
                return self._error(503, "data_unavailable")
            keys = self.headers.get_all('Idempotency-Key', [])
            if keys and (len(keys) != 1 or not _valid_run_id(keys[0])):
                return self._error(400, 'invalid_request')
            asynchronous = bool(keys and getattr(client, 'receipt_key', None))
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
                raw_portfolio = _read_portfolio_bytes(portfolio_path)
                if asynchronous and json.loads(raw_portfolio).get('portfolio_snapshot_id') != portfolio:
                    return self._error(409, 'unknown_portfolio')
                digest = hashlib.sha256(raw_portfolio).digest()
            except (OSError, ValueError, AttributeError, RecursionError):
                return self._error(503, "data_unavailable")
            try:
                options = {"description": description} if description else {}
                if end_date is not None:
                    options['end_date'] = end_date
                if ticket is not None:
                    if not asynchronous:
                        return self._error(400, 'invalid_request')
                    discovery.check_prepared_ticket(portfolio, digest, scenario, ticket)
                elif scenario and discovery is not None:
                    try:
                        options['recommendation'] = discovery.selected_recommendation(portfolio, digest, scenario)
                    except AgentRejected as exc:
                        if not (asynchronous and exc.code == 'recommendation_expired' and scenario.startswith('rec-')):
                            raise
                        # Lookup-only on the queue: replay an accepted key even if the Discovery cache was lost.
                if asynchronous:
                    body = _encode(client.submit(keys[0], scenario, portfolio, digest, **options))
                else:
                    body = _encode(client.run(scenario, portfolio, digest, **options))
            except AgentRejected as exc:
                payload = {"code": exc.code}
                if exc.detail is not None:
                    payload["detail"] = exc.detail
                return self._send(exc.status, _encode(_add_run_guidance(payload)))
            except AgentUnavailable:
                return self._error(503, "scenario_agent_unavailable")
            except ValueError:
                LOG.warning("Scenario Agent returned an invalid report")
                return self._error(502, "invalid_scenario_report")
            self._send(202 if asynchronous else 200, body)

    return Gateway


def main():
    logging.basicConfig(level=logging.INFO)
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
            discovery = DiscoveryClient(channel, os.environ["DISCOVERY_RPC_TOKEN"], portfolio, client,
                                        issued_db=os.getenv('DISCOVERY_ISSUED_DB'))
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
