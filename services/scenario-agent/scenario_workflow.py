"""Plan vetted recommendations or an explicit shock on an operator-enabled template."""

import hashlib
import hmac
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from secrets import randbelow
from uuid import UUID, uuid4

import grpc
from portfolio_snapshot import parse_portfolio, read_portfolio

pb, rpc = grpc.protos_and_services("scenario_agent/v1/scenario.proto")
report_pb, report_rpc = grpc.protos_and_services("result_delivery/v1/report.proto")
simulation_pb = grpc.protos("simulation_service/v1/simulation.proto")
registry_pb = grpc.protos("module_registry/v1/registry.proto")
market_pb, market_rpc = grpc.protos_and_services("market_data/v1/market.proto")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
LOG = logging.getLogger(__name__)


def _authorization(token):
    if not token or not re.fullmatch(r"[A-Za-z0-9]{32,}", token):
        raise ValueError("configure a token of at least 32 ASCII letters/digits")
    return "Bearer " + token


def _json_bytes(document):
    return json.dumps(document, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def _load_manifest(path):
    with path.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if not 0 < len(raw) <= 1024 * 1024:
        raise ValueError("invalid scenario manifest size")
    doc = json.loads(raw)
    if doc["schema_version"] != 1 or not isinstance(doc["scenarios"], list) or len(doc["scenarios"]) > 32:
        raise ValueError("invalid scenario manifest")
    entries, groups = {}, {}
    for entry in doc["scenarios"]:
        scenario_id = entry["scenario_id"]
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", scenario_id) or scenario_id in entries:
            raise ValueError("duplicate or invalid scenario ID")
        if not re.fullmatch(r"[0-9a-f]{64}", entry["portfolio_sha256"]):
            raise ValueError("expected portfolio SHA-256")
        if entry["kind"] not in ("portfolio", "global") or not all(
                isinstance(entry[key], str) and 0 < len(entry[key].strip()) <= 2000
                for key in ("title", "description", "source")):
            raise ValueError("expected pinned recommendation metadata")
        for key in ("source_ids", "assumptions"):
            items = entry.get(key, [])
            if not isinstance(items, list) or len(items) > 16 or not all(
                    isinstance(item, str) and 0 < len(item.strip()) <= 1000 for item in items):
                raise ValueError(f"invalid recommendation {key}")
        if not entry.get("source_ids"):
            raise ValueError("expected pinned recommendation sources")
        if any(type(entry.get(flag, False)) is not bool
               for flag in ("custom_oil_supply", "direct_equity_recommendation")):
            raise ValueError("scenario recipe flags must be boolean")
        if "variant_group" in entry:
            group = entry["variant_group"]
            if (not isinstance(group, dict) or set(group) != {"id", "title", "description", "label"}
                    or not all(isinstance(v, str) and 0 < len(v.strip()) <= 280 for v in group.values())
                    or not NAME.fullmatch(group["id"]) or entry.get("missing_modules")):
                raise ValueError("invalid parameter variant group")
            fixed = _json_bytes({k: entry.get(k) for k in ("portfolio_snapshot_id", "portfolio_sha256", "kind",
                                "base", "bindings", "market_baselines", "modules", "history_start", "rebalance", "modeled_bonds")})
            overrides = _json_bytes(entry["stress_drivers"])
            common = (fixed, group["title"], group["description"], sorted(entry["stress_drivers"]))
            expected, labels, stresses = groups.setdefault(group["id"], (common, set(), set()))
            if expected != common or group["label"] in labels or overrides in stresses or len(labels) >= 6:
                raise ValueError("group variants must use common inputs and distinct parameters (up to six)")
            labels.add(group["label"])
            stresses.add(overrides)
        entries[scenario_id] = entry
    return entries


def _custom_template(entries, portfolio):
    matches = []
    for entry in entries.values():
        if not entry.get("custom_oil_supply") or (entry.get("portfolio_snapshot_id"),
                entry["portfolio_sha256"]) != portfolio[:2]:
            continue
        try:
            base = entry["base"]
            field = base["fields"]["supply_ratio"]
            if (set(entry["stress_drivers"]) != {"supply_ratio"}
                    or base["drivers"]["supply_ratio"] != {"default": 1}
                    or field["kind"] != "number" or field["unit"] != "1"
                    or field.get("minimum", 0) > .8 or field.get("maximum", 1) < 1):
                raise ValueError("incompatible oil-supply template")
            _prepare(entry, portfolio)
        except (ValueError, KeyError, TypeError, ArithmeticError, RecursionError):
            return None
        matches.append(entry)
    return matches[0] if len(matches) == 1 else None


_CUSTOM_OIL = re.compile(r"Предложение нефти:[ \t]*[-−]([0-9]{1,2}(?:[.,][0-9]{1,2})?)[ \t]*%", re.IGNORECASE)


def _custom_entry(template, description):
    lines = description.splitlines()
    match = _CUSTOM_OIL.fullmatch(lines[-1]) if lines else None
    if not match or len(lines) > 2 or (len(lines) == 2 and not (
            lines[0].startswith("Гипотеза: ") and lines[0][len("Гипотеза: "):].strip())):
        raise ValueError("custom_needs_parameters")
    pct = Decimal(match[1].replace(",", "."))
    if not Decimal("0.01") <= pct <= 20:
        raise ValueError("custom_shock_out_of_range")
    result = {**template, "title": "Свой сценарий: снижение предложения нефти",
              "description": "Пользователь задал шок предложения нефти; эффект рассчитан по допущенной модели.",
              "source": "Пользовательское допущение; не подтверждённое событие",
              "source_ids": [],
              "assumptions": [f"Модельное снижение предложения нефти: {pct:f}%.",
                              "Горизонт, эластичность и рыночные ряды закреплены в шаблоне.",
                              "Фиксированные позиции; торговля и прогноз не моделируются."],
              "stress_drivers": {"supply_ratio": {"default": float(1 - pct / 100)}}}
    if len(lines) == 2:
        result["assumptions"].append(lines[0])
    result.pop("rebalance", None)
    return result


def _direct_recommendation_plan(hypothesis, entries, portfolio):
    """Instantiate a direct-price recipe, never infer an equity move from news."""
    if (hypothesis["kind"] != "portfolio" or hypothesis.get("outcomes") or hypothesis["assumptions"]
            or hypothesis.get("event_context")):
        return None
    match = re.fullmatch(r"Прямой стресс цены акций на ([0-9]{4}-[0-9]{2}-[0-9]{2}): (.+)\.",
                         hypothesis["description"])
    if not match:
        return None
    day, terms = match.groups()
    shocks = {}
    for term in terms.split(", "):
        part = re.fullmatch(r"([A-Z][A-Z0-9_]{0,23}) ([+−-])([0-9]{1,2}(?:\.[0-9]{1,2})?)%", term)
        if not part:
            return None
        ticker, sign, text = part.groups()
        amount = Decimal(text)
        if ticker in shocks or not 0 < amount <= 50 or ticker not in portfolio[3]:
            return None
        shocks[ticker] = 1 + (amount if sign == "+" else -amount) / 100
    if (not 1 <= len(shocks) <= 3
            or hypothesis["title"] != "Прямой стресс цены акций: " + ", ".join(shocks)):
        return None
    return _direct_recipe(shocks, entries, portfolio, day=day)


def _direct_recipe(shocks, entries, portfolio, *, day=None):
    overrides = {f"equity_price_ratio_{ticker}": {"default": float(ratio)} for ticker, ratio in shocks.items()}
    matches = []
    for entry in entries.values():
        if not entry.get("direct_equity_recommendation") or (entry["portfolio_snapshot_id"],
                entry["portfolio_sha256"]) != portfolio[:2]:
            continue
        base = entry["base"]
        timeline = base["timeline"]
        if (entry.get("custom_oil_supply") or entry.get("modeled_bonds") or "rebalance" in entry
                or "variant_group" in entry or timeline["start"] != timeline["end"]
                or (day is not None and timeline["start"] != day)
                or entry["stress_drivers"].keys() != overrides.keys()
                or any(base["drivers"].get(key) != {"default": 1} for key in overrides)):
            continue
        baselines = entry.get("market_baselines", {})
        for ticker in portfolio[3]:
            spec = baselines.get(ticker, {})
            price = f"asset_price_{ticker}"
            targets = {f"starting_{price}"} | ({price} if ticker not in shocks else set())
            if (spec.get("dataset") != f"moex.close.{ticker}" or spec.get("unit") != "RUB/share"
                    or not targets <= set(spec.get("drivers", ())) or price not in spec.get("initial", ())):
                break  # Never compute either branch from placeholder marks or lag seeds.
        else:
            matches.append(entry)
    if len(matches) != 1:
        return None
    return {**matches[0], "stress_drivers": overrides, "assumptions": [
        "Условный прямой стресс цены, не прогноз. Количество бумаг и остальные цены неизменны.",
    ]}


def _scenario_holdings(entry, portfolio):
    selected = entry.get("modeled_bonds", [])
    excluded = portfolio[4] if len(portfolio) > 4 else ()
    bonds = portfolio[5] if len(portfolio) > 5 else {}
    if (not isinstance(selected, list) or any(not isinstance(ticker, str) or ticker not in bonds for ticker in selected)
            or len(set(selected)) != len(selected)):
        raise ValueError("modeled_bonds must name unique educational bond holdings")
    if selected and ("rebalance" in entry or entry.get("custom_oil_supply")):
        raise ValueError("bond coverage is not supported in rebalance or custom templates")
    for ticker in selected:
        field = entry["base"]["fields"].get(f"position_value_{ticker}", {})
        if (field.get("kind"), field.get("unit")) != ("number", "RUB"):
            raise ValueError("modeled bond requires a ruble position value")
    return {**portfolio[3], **{ticker: bonds[ticker] for ticker in selected}}, tuple(
        ticker for ticker in excluded if ticker not in selected)


def _prepare(entry, portfolio):
    portfolio_id, digest, as_of = portfolio[:3]
    quantities, unmodeled = _scenario_holdings(entry, portfolio)
    if not quantities or (unmodeled and "rebalance" in entry):
        raise ValueError("unsupported holdings for this calculation")
    if (entry["portfolio_snapshot_id"], entry["portfolio_sha256"]) != (portfolio_id, digest):
        raise ValueError("scenario is pinned to another portfolio snapshot")
    base, stress_drivers = entry["base"], entry["stress_drivers"]
    if "modules" in base or not isinstance(stress_drivers, dict) or not stress_drivers:
        raise ValueError("expected common scenario specification and separate stress driver overrides")
    drivers = base["drivers"]
    if not stress_drivers.keys() <= drivers.keys() or any(name.startswith("quantity_") for name in stress_drivers):
        raise ValueError("stress can change only existing non-holdings drivers")
    authored_quantities = {name.removeprefix("quantity_"): Decimal(str(driver["default"]))
                           for name, driver in drivers.items() if name.startswith("quantity_")}
    if any(driver.get("periods") for name, driver in drivers.items() if name.startswith("quantity_")):
        raise ValueError("portfolio quantities must be fixed")
    if any(authored_quantities.get(ticker) != quantity for ticker, quantity in quantities.items()) or any(
            amount != 0 for ticker, amount in authored_quantities.items() if ticker not in quantities):
        raise ValueError("scenario quantities do not match the portfolio snapshot")
    start = date.fromisoformat(base["timeline"]["start"])
    end = date.fromisoformat(base["timeline"]["end"])
    if end < start or start <= as_of.astimezone(UTC).date():
        raise ValueError("start must follow the portfolio valuation day")
    history_start = date.fromisoformat(entry["history_start"])
    if history_start >= start:
        raise ValueError("history must start before simulation start")
    bindings = {alias: market_pb.Binding(dataset=binding["dataset"], unit=binding["unit"], lags=binding.get("lags", ()),
                                         carry_latest_hormuz=binding.get("carry_latest_hormuz", False))
                for alias, binding in entry["bindings"].items()}
    if set(bindings) != set(base.get("observed", {})):
        raise ValueError("expected a binding for every observed field and no extras")
    refs = entry["modules"]
    if not isinstance(refs, list) or len(refs) > 128 or any(
            not NAME.fullmatch(ref["id"]) or type(ref["version"]) is not int
            or not 1 <= ref["version"] <= 2_147_483_647 or not re.fullmatch(r"[A-Fa-f0-9]{64}", ref["sha256"])
            for ref in refs):
        raise ValueError("expected exact Registry module refs")
    modules = [registry_pb.ModuleRef(id=ref["id"], version=ref["version"], sha256=bytes.fromhex(ref["sha256"]))
               for ref in refs]
    if entry.get("module_drafts"):
        raise ValueError("use missing_modules instead of module_drafts")
    missing = entry.get("missing_modules", {})
    if not isinstance(missing, dict) or len(missing) > 4:
        raise ValueError("expected at most four missing module contracts")
    pinned = {ref.id for ref in modules}
    for module_id, contract in missing.items():
        if module_id in pinned or not NAME.fullmatch(module_id) or not isinstance(contract, dict):
            raise ValueError("invalid or already pinned module role")
        requirements = contract.get("requirements")
        if not isinstance(requirements, str) or not requirements.strip() or len(requirements.encode()) > 16_384:
            raise ValueError("invalid missing module requirements")
        outputs, contributions = (contract.get(key, []) for key in ("outputs", "contributions"))
        if not (outputs or contributions) or any(not isinstance(names, list) or len(names) > 64
                or any(not isinstance(n, str) or not NAME.fullmatch(n) for n in names)
                or len(set(names)) != len(names) for names in (outputs, contributions)):
            raise ValueError("invalid missing module field names")
        if not (set(outputs) <= base["fields"].keys() and set(contributions) <= base.get("reducers", {}).keys()):
            raise ValueError("missing module targets must be declared in the scenario")
    if missing and any(base["observed"][name]["kind"] not in ("number", "bool")
                       or base["observed"][name].get("unit", "1") != binding.unit
                       for name, binding in bindings.items()):
        raise ValueError("invalid observed field contract for Module Builder")
    if not 1 <= len(modules) + len(missing) <= 128 or len(pinned) != len(modules):
        raise ValueError("expected distinct exact Registry module refs")
    latest = entry.get("market_baselines", {})
    seen_targets = set()
    for key, spec in latest.items():
        targets = [(section, target) for section in ("drivers", "initial") for target in spec.get(section, [])]
        if not targets or type(spec["max_age_days"]) is not int or spec["max_age_days"] < 1:
            raise ValueError(f"{key}: expected targets and positive max_age_days")
        for section, target in targets:
            if ((section, target) in seen_targets or target.startswith("quantity_") or target in stress_drivers
                    or target not in base.get(section, {}) or base["fields"][target].get("unit") != spec["unit"]):
                raise ValueError(f"{key}: invalid or conflicting target {target}")
            if section == "drivers" and base[section][target].get("periods"):
                raise ValueError(f"{key}: market baseline driver cannot override a schedule")
            if section == "initial" and len(base[section][target]) != 1:
                raise ValueError(f"{key}: market baseline initial value requires a single seed")
            seen_targets.add((section, target))
    _rebalance_spec(entry, portfolio, base, latest)
    return start, end, bindings, modules, base, stress_drivers, latest, missing, history_start


def _rebalance_spec(entry, portfolio, base, latest):
    if "rebalance" not in entry:
        return None
    raw = entry["rebalance"]
    keys = {"sell_ticker", "buy_ticker", "target_weight_bp", "fee_bp", "sell_lot", "buy_lot"}
    if not isinstance(raw, dict) or set(raw) != keys:
        raise ValueError("expected a pinned rebalance specification")
    sell, buy = raw["sell_ticker"], raw["buy_ticker"]
    holdings = portfolio[3]
    if (not all(isinstance(t, str) and re.fullmatch(r"[A-Z0-9]{1,16}", t) for t in (sell, buy))
            or sell not in holdings or buy in holdings or not 1 <= len(holdings) <= 31):
        raise ValueError("rebalance requires a held source and an unheld destination")
    for key, low, high in (("target_weight_bp", 0, 4000), ("fee_bp", 0, 100),
                           ("sell_lot", 1, 100_000), ("buy_lot", 1, 100_000)):
        if type(raw[key]) is not int or not low <= raw[key] <= high:
            raise ValueError(f"invalid rebalance parameter: {key}")
    modeled = {name.removeprefix("quantity_") for name in base["drivers"] if name.startswith("quantity_")}
    if not (set(holdings) | {buy}) <= modeled:
        raise ValueError("rebalance must model every holding and its destination")
    for ticker in set(holdings) | {buy}:
        if not any(spec["dataset"] == f"moex.close.{ticker}" and spec["unit"] == "RUB/share"
                   and f"asset_price_{ticker}" in spec.get("initial", ()) for spec in latest.values()):
            raise ValueError(f"missing pre-shock closing mark for {ticker}")
    return report_pb.RebalanceSpec(**raw)


class ScenarioAgent(rpc.ScenarioAgentServicer, report_rpc.ScenarioPlannerServicer):
    def __init__(self, comparison, portfolio, manifest, gateway_token, simulation_token, *,
                 market, probe_token, plan_token=None, builder=None, builder_token=None, review=None, review_token=None):
        self.comparison, self.portfolio, self.manifest = comparison, portfolio, manifest
        tokens = [t for t in (gateway_token, simulation_token, probe_token, plan_token, builder_token, review_token)
                  if t is not None]
        if len(set(tokens)) != len(tokens):
            raise ValueError("Scenario Agent capabilities must differ")
        self.plan_auth = _authorization(plan_token) if plan_token else None
        self.builder, self.review = builder, review
        self.can_generate = bool(plan_token and builder is not None and review is not None and builder_token and review_token)
        self.builder_metadata = (("authorization", _authorization(builder_token)),) if builder_token else ()
        self.review_metadata = (("authorization", _authorization(review_token)),) if review_token else ()
        self.market = market
        self.probe_metadata = (("authorization", _authorization(probe_token)),)
        self.gateway_auth = _authorization(gateway_token)
        self.simulation_metadata = (("authorization", _authorization(simulation_token)),) if comparison else ()

    def _authorize(self, context, expected):
        values = [value for key, value in context.invocation_metadata() if key == "authorization"]
        if not expected or len(values) != 1 or not values[0].isascii() or not hmac.compare_digest(values[0], expected):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Scenario Agent capability required")

    def _load(self, context):
        try:
            portfolio = (read_portfolio(self.portfolio, include_bond_quantities=True) if isinstance(self.portfolio, Path)
                         else parse_portfolio(self.portfolio.read(), include_bond_quantities=True))
            return portfolio, _load_manifest(self.manifest)
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError, RecursionError):
            LOG.warning("Scenario Agent could not load portfolio or manifest")
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "invalid or unavailable scenario configuration")

    def ListSupported(self, request, context):
        self._authorize(context, self.gateway_auth)
        portfolio, entries = self._load(context)
        result = pb.SupportedResponse()
        if (request.portfolio_snapshot_id, request.portfolio_sha256.hex()) != portfolio[:2]:
            return result
        custom_template = _custom_template(entries, portfolio)
        availability = {}
        for ident, entry in entries.items():
            try:
                start, end, bindings, _, _, _, latest, missing, _ = _prepare(entry, portfolio)
            except (ValueError, KeyError, TypeError, ArithmeticError, RecursionError):
                LOG.warning("Invalid scenario manifest entry: %s", ident)
                continue
            available = not missing or self.can_generate
            if available and (bindings or latest):
                cutoff = (start - timedelta(days=1)).isoformat()
                if cutoff not in availability:
                    remaining = context.time_remaining()
                    if not context.is_active() or (remaining is not None and remaining <= 0):
                        context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "catalog deadline exceeded")
                    try:
                        availability[cutoff] = self.market.CheckArchive(market_pb.ArchiveRequest(as_of=cutoff),
                            metadata=self.probe_metadata, timeout=min(remaining, 1) if remaining is not None else 1
                        ).available
                    except grpc.RpcError:
                        availability[cutoff] = False
                available = availability[cutoff]
            if entry is custom_template and available:
                result.custom_oil_supply_supported = True
                result.custom_start_date = start.isoformat()
                result.custom_end_date = end.isoformat()
            group = entry.get("variant_group", {})
            result.scenarios.add(scenario_id=ident, end_date=end.isoformat(), title=entry["title"],
                                 variant_group=group.get("id", ""), group_title=group.get("title", ""),
                                 group_description=group.get("description", ""), variant_label=group.get("label", ""),
                                 description=entry["description"], source_ids=entry["source_ids"],
                                 assumptions=entry.get("assumptions", []), kind=entry["kind"],
                                 available=available)
        return result

    def _historical_close_plan(self, hypothesis, entries, portfolio, context):
        if (hypothesis["kind"] != "portfolio" or hypothesis.get("outcomes") or hypothesis["assumptions"]
                or hypothesis.get("event_context") or "SBER" not in portfolio[3]):
            return None
        match = re.fullmatch(r"Повтор закрытий MOEX для SBER на ([0-9]{4}-[0-9]{2}-[0-9]{2}): "
                             r"([+-][0-9]{1,2}\.[0-9]{2})% к предыдущему закрытию\. "
                             r"Однократная переоценка; остальные цены неизменны\. Не прогноз\.",
                             hypothesis["description"])
        if not match or hypothesis["title"] != "Повтор движения SBER " + match[1]:
            return None
        day = date.fromisoformat(match[1])
        cutoff = portfolio[2].astimezone(UTC).date()
        if not 0 <= (cutoff - day).days <= 7:
            return None
        try:
            move = self.market.EquityCloseMove(market_pb.EquityCloseMoveRequest(ticker="SBER",
                day=day.isoformat(), as_of=cutoff.isoformat()), metadata=self.probe_metadata,
                timeout=self._time_left(context, 2))
        except grpc.RpcError as error:
            LOG.info("Market close for recommendation unavailable: %s", error.code().name)
            return None
        close, previous = Decimal(str(move.close)), Decimal(str(move.previous_close))
        if (not close.is_finite() or not previous.is_finite() or min(close, previous) <= 0
                or not date.fromisoformat(move.previous_day) < day):
            return None
        ratio = close / previous
        if (not Decimal("0.5") <= ratio <= Decimal("1.5") or ratio == 1
                or ((ratio - 1) * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) != Decimal(match[2])):
            return None
        plan = _direct_recipe({"SBER": ratio}, entries, portfolio)
        if plan is not None:
            plan["assumptions"].append(f"MOEX SBER: {move.previous_day} — {previous} ₽, {day} — {close} ₽. "
                                       "Стресс повторяет отношение двух закрытий, не причину движения.")
        return plan

    def _comparison_request(self, request, run_id, context):
        portfolio, entries = self._load(context)
        if (bool(request.scenario_id) == bool(request.custom_description)
                or (request.recommendation_json and not request.scenario_id)):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected one scenario input")
        if request.portfolio_snapshot_id != portfolio[0]:
            context.abort(grpc.StatusCode.NOT_FOUND, "scenario not vetted for this portfolio")
        if len(request.portfolio_sha256) != 32:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "portfolio SHA-256 required")
        if not hmac.compare_digest(request.portfolio_sha256.hex(), portfolio[1]):
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "Gateway and Scenario Agent have different portfolios")
        scenario_id = request.scenario_id
        plan_assumptions = ()
        if request.custom_description:
            description = request.custom_description
            if len(description) > 1000 or description != description.strip():
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid custom scenario description")
            if not any(line.casefold().startswith("предложение нефти:") for line in description.splitlines()):
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "custom_model_unavailable")
            template = _custom_template(entries, portfolio)
            if template is None:
                context.abort(grpc.StatusCode.NOT_FOUND, "custom_template_unavailable")
            try:
                entry = _custom_entry(template, description)
            except ValueError as exc:
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
            scenario_id = f"custom-{run_id}"
        elif request.recommendation_json or scenario_id.startswith("rec-"):
            payload = request.recommendation_json
            if (not 0 < len(payload) <= 16 * 1024 or
                    scenario_id != "rec-" + hashlib.sha256(request.portfolio_sha256 + payload).hexdigest()):
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid recommendation selection")
            try:
                hypothesis = json.loads(payload)
                provenance = {key: hypothesis[key] for key in ("title", "description", "source_ids", "assumptions", "kind")}
                if (any(not isinstance(provenance[key], str) or not provenance[key].strip()
                        for key in ("title", "description", "kind"))
                        or any(not isinstance(provenance[key], list) or not all(isinstance(item, str)
                               for item in provenance[key]) for key in ("source_ids", "assumptions"))
                        or not provenance["source_ids"]):
                    raise ValueError("invalid recommendation fields")
            except (TypeError, ValueError, KeyError, RecursionError):
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid recommendation selection")
            entry = entries.get(scenario_id)
            if entry is None:
                try:
                    entry = (_direct_recommendation_plan(hypothesis, entries, portfolio)
                             or self._historical_close_plan(hypothesis, entries, portfolio, context))
                except (TypeError, ValueError, KeyError, ArithmeticError, RecursionError):
                    LOG.warning("Invalid recommendation recipe")
                if entry is None:
                    context.abort(grpc.StatusCode.FAILED_PRECONDITION, "recommendation_plan_unavailable")
            plan_assumptions = entry.get("assumptions", ())
            entry = {**entry, **provenance, "source": "Scenario Discovery"}
        else:
            entry = entries.get(scenario_id)
            if not entry:
                context.abort(grpc.StatusCode.NOT_FOUND, "scenario not vetted for this portfolio")
        try:
            _, _, bindings, modules, base, stress_drivers, latest, missing, history_start = _prepare(entry, portfolio)
            assumptions = list(entry.get("assumptions", []))
            assumptions.extend(f"Допущение расчётного плана: {item}" for item in plan_assumptions
                               if item not in assumptions)
            quantities, unmodeled = _scenario_holdings(entry, portfolio)
            if unmodeled:
                assumptions.append("Облигации не входят в базовую и стрессовую оценки: " + ", ".join(unmodeled) + ".")
            market = report_pb.MarketInputs(history_start=history_start.isoformat(), bindings=bindings)
            for key, spec in latest.items():
                market.baselines[key].CopyFrom(report_pb.MarketBaseline(
                    binding=market_pb.Binding(dataset=spec["dataset"], unit=spec["unit"]),
                    max_age_days=spec["max_age_days"], drivers=spec.get("drivers", ()), initial=spec.get("initial", ()),
                ))
            stress = {**base, "drivers": {**base["drivers"], **stress_drivers}}
            if any(binding.carry_latest_hormuz for binding in bindings.values()):
                assumptions.append("Последний опубликованный квартальный транзит используется как базовый уровень.")
            comparison = report_pb.ComparisonRequest(
                context=report_pb.ReportContext(run_id=run_id, scenario_id=scenario_id,
                    title=entry["title"], portfolio_snapshot_id=portfolio[0], source=entry["source"],
                    assumptions=assumptions, source_ids=entry["source_ids"],
                    portfolio_sha256=request.portfolio_sha256, selection_reason=entry["description"],
                    selected_recommendation_json=request.recommendation_json,
                    shock_overrides=[f"{name} ({base['fields'][name]['unit']}): "
                                     f"{_json_bytes(value).decode()}"
                                     for name, value in sorted(stress_drivers.items())]),
                base=simulation_pb.RunRequest(run_id=run_id, scenario_yaml=_json_bytes(base), modules=modules),
                market_inputs=market,
                stress_scenario_yaml=_json_bytes(stress), tickers=sorted(quantities),
                unmodeled_positions=len(unmodeled),
            )
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError, RecursionError) as exc:
            LOG.warning("Scenario inputs unavailable: %s", exc)
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "scenario inputs unavailable")
        if "rebalance" in entry:
            comparison.rebalance.CopyFrom(report_pb.RebalanceSpec(**entry["rebalance"]))
        return comparison, missing

    def BuildScenario(self, request, context):
        self._authorize(context, self.plan_auth)
        try:
            run_id = str(UUID(request.run_id))
        except ValueError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected run UUID")
        comparison, missing = self._comparison_request(request.selection, run_id, context)
        if missing and not self.can_generate:
            context.abort(grpc.StatusCode.UNAVAILABLE, "automatic module qualification unavailable")
        generated = []
        if missing:
            base = json.loads(comparison.base.scenario_yaml)
            observed = {name: {"dataset": binding.dataset, "kind": base["observed"][name]["kind"],
                               "unit": binding.unit} for name, binding in comparison.market_inputs.bindings.items()}
            scope = {"fields": sorted(base["fields"]), "observed": observed}
            generated = [self._build_and_review(module_id, contract, run_id, context, scope)
                         for module_id, contract in sorted(missing.items())]
        comparison.base.modules.extend(item.ref for item in generated)
        return report_pb.PlannedScenario(comparison=comparison, generated=generated)

    @staticmethod
    def _time_left(context, limit):
        remaining = context.time_remaining()
        if not context.is_active() or (remaining is not None and remaining <= 0):
            context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "module qualification deadline exceeded")
        return min(remaining, limit) if remaining is not None else limit

    def _build_and_review(self, module_id, contract, run_id, context, scope):
        build_pb = grpc.protos("module_builder/v1/builder.proto")
        review_pb = grpc.protos("review_agent/v1/review.proto")
        for _ in range(2):
            job = build_pb.BuildRequest(origin_run_id=run_id, module_id=module_id,
                version=1 + randbelow(2_147_483_647), requirements=contract["requirements"],
                outputs=contract.get("outputs", []), contributions=contract.get("contributions", []), scope=scope)
            try:
                ref = self.builder.Build(job, metadata=self.builder_metadata, timeout=self._time_left(context, 260))
            except grpc.RpcError as exc:
                if exc.code() == grpc.StatusCode.ALREADY_EXISTS:
                    continue
                LOG.warning("Module role %s build failed: %s", module_id, exc.code().name)
                context.abort(exc.code(), "module build failed")
            break
        else:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "could not allocate a module version")
        if ref.id != job.module_id or ref.version != job.version or len(ref.sha256) != 32:
            context.abort(grpc.StatusCode.INTERNAL, "Builder returned a different module reference")
        try:
            receipt = self.review.Review(review_pb.ReviewRequest(ref=ref), metadata=self.review_metadata,
                                         timeout=self._time_left(context, 155))
        except grpc.RpcError as exc:
            LOG.warning("Module role %s review unavailable: %s", module_id, exc.code().name)
            context.abort(exc.code(), "module review unavailable")
        if receipt.outcome != registry_pb.PASSED or not receipt.review_id:
            LOG.warning("Module role %s did not pass review", module_id)
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "module_review_failed")
        return report_pb.ModuleQualification(ref=ref, review_id=receipt.review_id)

    def RunScenario(self, request, context):
        self._authorize(context, self.gateway_auth)
        if self.comparison is None:
            context.abort(grpc.StatusCode.UNIMPLEMENTED, "use Simulation Service ScenarioRunner")
        comparison, missing = self._comparison_request(request, str(uuid4()), context)
        if missing:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "use Simulation Service for missing modules")
        timeout = context.time_remaining()
        if not context.is_active() or (timeout is not None and timeout <= 0):
            context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "scenario deadline exceeded")
        try:
            return self.comparison.RunComparison(comparison, metadata=self.simulation_metadata,
                                                 timeout=min(timeout, 120) if timeout is not None else 120)
        except grpc.RpcError as exc:
            status = exc.code()
            if status == grpc.StatusCode.INVALID_ARGUMENT:
                status = grpc.StatusCode.FAILED_PRECONDITION
            context.abort(status, "simulation comparison failed")


def create_server(agent):
    server = grpc.server(ThreadPoolExecutor(max_workers=4), maximum_concurrent_rpcs=4)
    rpc.add_ScenarioAgentServicer_to_server(agent, server)
    report_rpc.add_ScenarioPlannerServicer_to_server(agent, server)
    return server


def main():
    logging.basicConfig(level=logging.INFO)
    from contextlib import ExitStack

    with ExitStack() as stack:
        plan_token = os.getenv("SCENARIO_PLAN_TOKEN") or None
        comparison = None
        if not plan_token:
            channel = stack.enter_context(grpc.insecure_channel(os.getenv("SIMULATION_TARGET", "simulation-service:50052")))
            comparison = report_rpc.ComparisonServiceStub(channel)
        builder = None
        if builder_token := os.getenv("BUILDER_WORKFLOW_TOKEN"):
            builder_channel = stack.enter_context(grpc.insecure_channel(os.getenv("BUILDER_TARGET", "module-builder:50051")))
            builder = grpc.services("module_builder/v1/builder.proto").ModuleBuilderStub(builder_channel)
        review = None
        if review_token := os.getenv("REVIEW_WORKFLOW_TOKEN"):
            review_channel = stack.enter_context(grpc.insecure_channel(os.getenv("REVIEW_TARGET", "review-agent:50051")))
            review = grpc.services("review_agent/v1/review.proto").ReviewAgentStub(review_channel)
        market = stack.enter_context(grpc.insecure_channel(os.getenv("MARKET_DATA_TARGET", "market-data-rpc:50057")))
        if os.getenv("PORTFOLIO_RPC_TARGET"):
            from portfolio_client import PortfolioClient

            portfolio_channel = stack.enter_context(grpc.insecure_channel(os.environ["PORTFOLIO_RPC_TARGET"]))
            portfolio = PortfolioClient(portfolio_channel, os.environ["PORTFOLIO_RPC_TOKEN"])
        else:
            portfolio = Path(os.environ["PORTFOLIO_PATH"])
        agent = ScenarioAgent(comparison, portfolio,
                              Path(os.environ["SCENARIO_MANIFEST_PATH"]), os.environ["SCENARIO_AGENT_GATEWAY_TOKEN"],
                              os.getenv("SIMULATION_AGENT_TOKEN"), market=market_rpc.MarketDataStub(market),
                              probe_token=os.environ["MARKET_DATA_PROBE_TOKEN"], plan_token=plan_token,
                              builder=builder, builder_token=builder_token or None,
                              review=review, review_token=review_token or None)
        server = create_server(agent)
        server.add_insecure_port("0.0.0.0:50053")
        server.start()
        server.wait_for_termination()


if __name__ == "__main__":
    main()
