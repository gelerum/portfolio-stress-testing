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
from urllib.error import URLError
from uuid import UUID, uuid4

import grpc
import issuer_interest
import tanker_flow_intake as tanker_flow
import yaml
from portfolio_snapshot import parse_portfolio, read_portfolio
from price_level import (
    BASE_PRICE_SHA,
    MAX_PRICE_SHOCK_PCT,
    PORTFOLIO_SHA,
    PORTFOLIO_VERSION,
    PRICE_SENSITIVITY_PCT,
    ROLE,
    SLOTS,
    build_entry,
    compatible_price_module,
    sensitivity,
    valuation_day,
)
from semantic_planner import InterestPlan, InvalidProposal, PlanningGap, SemanticPlanner
from tanker_flow_intake import TankerParametersRequired, parse_tanker_intake

# A constrained binding for fixed-base cost: affirm the premium decrease and
# preserve the unchanged restriction. Extra clauses never silently disappear.
GULF_PREMIUM = re.compile(
    r"(?:Иран и Израиль прекращают огонь|Израиль и Иран договариваются о прекращении огня)\. "
    r"(?:Страховые ставки для судов в Персидском заливе снижаются, но ограничения на экспорт иранской нефти остаются"
    r"|Страхование судов в Персидском заливе дешевеет, но ограничения на экспорт иранской нефти сохраняются)\.", re.IGNORECASE,
)

BOSPORUS_RESTRICTION = re.compile(
    r"(?:Турция на три месяца ограничивает проход нефтяных танкеров через Босфор из-за новых требований к безопасности\. "
    r"Контейнерные перевозки продолжаются без ограничений"
    r"|Из-за новых требований безопасности Турция ограничивает проход нефтяных танкеров через Босфор на три месяца\. "
    r"Контейнеров ограничения не касаются)\.", re.IGNORECASE,
)
PANAMA_CONTRACTS = re.compile(
    r"(?:Панама снимает ограничения на проход через Панамский канал, но перевозчики не могут сразу вернуть прежние маршруты: "
    r"контракты на обходные рейсы заключены ещё на квартал"
    r"|Ограничения на проход через Панамский канал сняты\. Возврат прежних маршрутов задерживают действующие ещё квартал "
    r"контракты на обходные рейсы)\.", re.IGNORECASE,
)

OPEC_QUOTA_SEQUENCE = re.compile(
    r"(?:США смягчают нефтяные санкции против Венесуэлы, но через месяц ОПЕК\+ снижает квоты на добычу\. "
    r"Размер сокращения заранее не объявлен|США ослабляют нефтяные санкции против Венесуэлы\. Через месяц ОПЕК\+ "
    r"уменьшает квоты на добычу, не объявляя размер сокращения заранее)\.", re.IGNORECASE,
)
EU_LNG_CONTRACTS = re.compile(
    r"(?:ЕС вводит запрет на новые контракты на российский СПГ, но разрешает исполнять действующие до конца следующей зимы"
    r"|Евросоюз запрещает заключать новые контракты на российский СПГ, однако позволяет исполнять действующие "
    r"до конца следующей зимы)\.", re.IGNORECASE,
)

# Conservative bindings to reviewed hypotheses. Each entry selects one measured
# channel; other clauses remain in the original text and explicit limitations.
TRADE_COHORTS = {
    ("Приднестровье возвращается под управление Молдовы на правах автономии. Украина открывает грузовые переходы, "
     "но переход региона на молдавские налоговые правила растягивается на два года."):
        ("UKRAINE_MOLDOVA_FREIGHT", "Дополнительный грузопоток через открытые переходы Украины",
         "Эталонный объём грузов рассматриваемой группы за условное окно",
         "Доля объёма с новым доступом", "Доля нового доступа, реализованная в перевозках",
         "Автономия сохранена; двухлетний переход на налоговые правила не моделируется. Окно для грузов не датируется."),
    ("Армения выходит из ОДКБ, но остаётся в ЕАЭС. Одновременно Турция открывает сухопутную границу для грузов, "
     "но не для пассажиров."):
        ("TURKEY_ARMENIA_FREIGHT", "Грузопоток через открытую сухопутную границу Турции и Армении",
         "Эталонный объём грузов, потенциально следующих через эту границу",
         "Доля грузов, допущенная к наземному проходу", "Доля допущенных грузов, реально выбравшая проход",
         "Пассажиры исключены; сохранение участия в ЕАЭС не заменено выходом из ЕАЭС. Таможенные ставки не оценивались."),
    ("Сербия признаёт Косово, но не вступает в НАТО. ЕС снимает ограничения на финансирование инфраструктуры, "
     "однако переговоры о членстве Сербии не ускоряются."):
        ("SERBIA_INFRASTRUCTURE_FINANCING", "Условное финансирование инфраструктуры Сербии",
         "Эталонная стоимость пула инфраструктурных проектов",
         "Доля стоимости проектов, получивших право на финансирование ЕС", "Доля допустимой стоимости, которую финансирует ЕС",
         "Признание не означает вступление в НАТО или ускорение переговоров о членстве в ЕС. Фактических выплат не предполагаем."),
    ("Россия и Украина заключают перемирие на два года, не решая вопрос о статусе территорий. ЕС разрешает часть "
     "гражданской торговли, но финансовые санкции и заморозка активов сохраняются."):
        ("EU_CIVILIAN_TRADE_ELIGIBILITY", "Условный объём вновь разрешённой гражданской торговли ЕС",
         "Эталонный объём рассматриваемой гражданской торговли за два года перемирия",
         "Доля ранее ограниченного оборота, которую разрешили", "Доля разрешённого оборота при прочих действующих ограничениях",
         "Территориальный статус не решён. Финансовые санкции и заморозка сохраняются; возможность платежей не предполагается."),
    ("Китай и Тайвань восстанавливают прямое грузовое сообщение. США при этом ужесточают экспортный контроль "
     "на оборудование для производства передовых чипов."):
        ("CHINA_TAIWAN_DIRECT_FREIGHT", "Условная доля грузов на прямых рейсах Китай — Тайвань",
         "Эталонный объём грузов между Китаем и Тайванем, а не объём мировой торговли",
         "Доля грузов, пригодных для прямого сообщения", "Доля пригодных грузов, переключившаяся на прямой маршрут",
         "Переключение не означает прироста всего оборота. Экспортный контроль США по оборудованию — отдельный непокрытый эффект."),
    ("США и Китай отменяют часть взаимных пошлин на электронику, но Китай на полгода ограничивает экспорт ряда "
     "редкоземельных материалов."):
        ("ELECTRONICS_TARIFF_SAVINGS", "Снижение пошлин на электронику при фиксированной стоимости",
         "Эталонная таможенная стоимость электроники по одному направлению торговли",
         "Доля таможенной стоимости под отменёнными пошлинами", "Снижение адвалорной ставки в процентных пунктах",
         "Направления не суммируются. Полугодовое ограничение редкоземельного экспорта — отдельный непокрытый эффект; прохода в цены нет."),
    ("Индия отменяет запрет на экспорт риса в тот же месяц, когда Филиппины из-за неурожая начинают экстренные "
     "закупки. Объём закупок не объявлен."):
        ("PHILIPPINES_RICE_DEMAND_COVERAGE", "Условное покрытие экстренного спроса Филиппин рисом из Индии",
         "Весь не объявленный объём экстренного спроса Филиппин за тот же месяц",
         "Доля спроса, потенциально покрываемая доступным индийским рисом", "Доля потенциального объёма, реализованная в поставках",
         "Начало закупок и снятие запрета происходят в один месяц. Тоннаж, фактические закупки, дефицит и цена не оценивались."),
}

MAGHREB_HYPOTHESIS = (
    "Алжир и Марокко восстанавливают дипломатические отношения. "
    "Газопровод через Марокко снова запускают, но первые полгода он работает на половине мощности."
)
MAGHREB_DATASET = "eia.maghreb_europe.reference_capacity"

STATED_TRANSFER_HYPOTHESIS = (
    "Евросоюз объявляет о разморозке части российских частных активов, а через неделю суд приостанавливает решение. "
    "За эту неделю ни одного перевода не успевают провести."
)

pb, rpc = grpc.protos_and_services("scenario_agent/v1/scenario.proto")
report_pb, report_rpc = grpc.protos_and_services("result_delivery/v1/report.proto")
simulation_pb = grpc.protos("simulation_service/v1/simulation.proto")
registry_pb, registry_rpc = grpc.protos_and_services("module_registry/v1/registry.proto")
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
    unpriced = set(entry.get('unpriced_equities', ()))
    if (not unpriced <= portfolio[3].keys() or unpriced & entry.get('market_baselines', {}).keys()
            or any(f'equity_price_ratio_{ticker}' in entry['stress_drivers'] for ticker in unpriced)
            or (unpriced and (selected or 'rebalance' in entry))):
        raise ValueError('invalid partial equity coverage')
    return {**{ticker: quantity for ticker, quantity in portfolio[3].items() if ticker not in unpriced},
            **{ticker: bonds[ticker] for ticker in selected}}, (*sorted(unpriced), *(
                ticker for ticker in excluded if ticker not in selected))


def _prepare(entry, portfolio):
    portfolio_id, digest, as_of = portfolio[:3]
    factor_only = entry.get("issuer_interest") or entry.get("tanker_flow")
    quantities, unmodeled = ({}, ()) if factor_only else _scenario_holdings(entry, portfolio)
    if (not quantities and not factor_only) or (unmodeled and "rebalance" in entry):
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


def _selectable_end_dates(ident, entry, start, end, base, missing):
    # Only shorten an existing prepared plan; never modify a generated plan or pinned snapshot.
    if (ident.startswith('rec-') or start >= end or missing or entry.get('issuer_interest')
            or entry.get('expected_snapshot_sha256') or entry.get('variant_group')):
        return []
    if (end - start).days >= 3660:
        return []
    sessions = base['timeline'].get('sessions')
    if sessions is None:
        return [(start + timedelta(days=index)).isoformat() for index in range((end - start).days + 1)]
    days = {date.fromisoformat(day) for day in sessions}
    if len(days) < 2 or any(day < start or day > end for day in days):
        return []
    return [day.isoformat() for day in sorted(days | {end})]


def _shorten_drivers(drivers, end_date):
    return {key: ({**driver, 'periods': [{**period, 'end': min(period['end'], end_date)}
                                       for period in driver['periods'] if period['start'] <= end_date]}
                  if driver.get('periods') else driver) for key, driver in drivers.items()}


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
                 market, probe_token, plan_token=None, builder=None, builder_token=None, review=None, review_token=None,
                 planner=None, registry=None, registry_token=None):
        self.comparison, self.portfolio, self.manifest = comparison, portfolio, manifest
        self.planner, self.registry = planner, registry
        auto_parameters = os.getenv("SCENARIO_AUTO_PARAMETERS", "1")
        if auto_parameters not in ("0", "1"):
            raise ValueError("SCENARIO_AUTO_PARAMETERS must be 0 or 1")
        self.auto_parameters = auto_parameters == "1"
        if planner and (registry is None or not registry_token):
            raise ValueError("semantic planning requires Registry access")
        self.registry_metadata = (("authorization", _authorization(registry_token)),) if registry_token else ()
        tokens = [t for t in (gateway_token, simulation_token, probe_token, plan_token, builder_token, review_token,
                              registry_token)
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

    @staticmethod
    def _week(entry):
        start = date.fromisoformat(entry['base']['timeline']['start'])
        if start.weekday() != 0:
            raise ValueError('pinned weekly demonstration must start on Monday')
        # Fixed demonstration dates, not a calendar generator for arbitrary dates.
        sessions = [(start + timedelta(days=index)).isoformat() for index in range(5)]
        base = {**entry['base'], 'timeline': {'start': sessions[0], 'end': sessions[-1], 'sessions': sessions}}
        assumptions = [note.replace('горизонт — одна сессия', 'горизонт — пять сессий')
                       for note in entry.get('assumptions', [])]
        assumptions.append('Пять расчётных сессий. Шок уровня применяется один раз и удерживается; это сценарная траектория, не прогноз котировок.')
        return {**entry, 'base': base, 'assumptions': assumptions}

    @staticmethod
    def _prepared_equities(portfolio):
        if portfolio[:2] not in {
            ('demo-diversified-a7c0c2058a36372fed2d9366',
             '3043411880e1d560b112f9ee9846ba3832c5eeb221be8df36292071c8446cf43'),
            ('demo-diversified-31e93eeb2fffc970c4675ffb',
             '81ad1b1a4613f49ecefdaaa5bad88b058bb5d854bbf47d8374ffbc1cb1119db9'),
        }:
            return {}
        valuation = registry_pb.ModuleRef(id='portfolio', version=PORTFOLIO_VERSION, sha256=PORTFOLIO_SHA)
        price = registry_pb.ModuleRef(id=ROLE, version=1, sha256=BASE_PRICE_SHA)
        day = portfolio[2].astimezone(UTC).date()
        entries = {}
        for suffix, title, ratios in (
            ('sber-down-7', 'Акции Сбера дешевеют на 7%', {'SBER': Decimal('0.93')}),
            ('ydex-up-8', 'Акции Яндекса дорожают на 8%', {'YDEX': Decimal('1.08')}),
            ('t-nlmk-down', 'Акции Т-Технологий дешевеют на 5%, НЛМК — на 10%',
             {'T': Decimal('0.95'), 'NLMK': Decimal('0.90')}),
        ):
            ident = f'demo-diversified-{suffix}'
            plan = build_entry(portfolio, valuation_day(day), ratios, valuation, price)
            entries[ident] = ScenarioAgent._week({**plan, 'scenario_id': ident, 'kind': 'portfolio', 'title': title,
                              'description': title + '. Прочие котировки фиксированы.',
                              'source': 'Заранее заданный учебный ценовой шок, не прогноз.',
                              'source_ids': [f'prepared:{ident}'],
                              'observation_as_of': (day - timedelta(days=1)).isoformat()})
        return entries

    def _prepared_market_snapshot(self, entry, start, bindings, latest, context):
        query = market_pb.SnapshotRequest(history_start=entry['history_start'],
            simulation_start=start.isoformat(), observation_as_of=entry['observation_as_of'], bindings=bindings)
        for key, mark in latest.items():
            query.baselines[key].CopyFrom(market_pb.Binding(dataset=mark['dataset'], unit=mark['unit']))
        coverage = self.market.CheckCoverage(query, metadata=self.probe_metadata, timeout=self._time_left(context, 5))
        if len(coverage.snapshot_sha256) != 32 or set(coverage.baselines) != set(latest):
            raise ValueError('incomplete prepared market snapshot')
        return coverage.snapshot_sha256

    def _load(self, context):
        try:
            portfolio = (read_portfolio(self.portfolio, include_bond_quantities=True) if isinstance(self.portfolio, Path)
                         else parse_portfolio(self.portfolio.read(), include_bond_quantities=True))
            entries = _load_manifest(self.manifest)
            fixed = self._prepared_equities(portfolio)
            brent = entries.get('demo-diversified-brent-cut-10')
            if fixed and brent and (brent['portfolio_snapshot_id'], brent['portfolio_sha256']) == portfolio[:2]:
                ident = 'demo-diversified-brent-cut-10-week'
                week = self._week({**brent, 'scenario_id': ident, 'custom_oil_supply': False})
                week.pop('variant_group', None)
                fixed[ident] = week
            return portfolio, {**entries, **fixed}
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
        fixed_equities = self._prepared_equities(portfolio)
        price_ready = None
        for ident, entry in entries.items():
            try:
                start, end, bindings, _, base, _, latest, missing, _ = _prepare(entry, portfolio)
                end_dates = _selectable_end_dates(ident, entry, start, end, base, missing)
                limited = bool(entry.get('issuer_interest') or _scenario_holdings(entry, portfolio)[1])
            except (ValueError, KeyError, TypeError, ArithmeticError, RecursionError):
                LOG.warning("Invalid scenario manifest entry: %s", ident)
                continue
            if request.prepared_only and (missing or ident.startswith('rec-')):
                continue
            available = not missing or self.can_generate
            if available and ident in fixed_equities:
                if price_ready is None:
                    price_ready = False
                    try:
                        origin = str(uuid4())
                        for ref in (registry_pb.ModuleRef(id=item['id'], version=item['version'],
                                                         sha256=bytes.fromhex(item['sha256'])) for item in entry['modules']):
                            admitted = self.registry.Resolve(registry_pb.ResolveRequest(ref=ref, run_id=origin),
                                metadata=self.registry_metadata, timeout=self._time_left(context, 1))
                            if (admitted.ref != ref or admitted.status != registry_pb.DEVELOPER_APPROVED
                                    or hashlib.sha256(admitted.yaml).digest() != bytes(ref.sha256)):
                                raise ValueError('fixed scenario does not have an exact admitted module')
                        self._prepared_market_snapshot(entry, start, bindings, latest, context)
                        price_ready = True
                    except (grpc.RpcError, ValueError):
                        pass
                available = price_ready
            elif available and (bindings or latest):
                cutoff = entry.get('observation_as_of') or (start - timedelta(days=1)).isoformat()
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
                                 available=available, prepared=available and not missing,
                                 limited_portfolio_coverage=limited, selectable_end_dates=end_dates if available else ())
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
            if error.code() == grpc.StatusCode.UNAVAILABLE and error.details() in (
                'market_data_recovery_pending', 'market_data_recovery_failed',
            ):
                context.abort(error.code(), error.details())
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

    def _approved(self, role, run_id, context, *, tickers=(), generated=None):
        def approved_refs():
            cursor = PORTFOLIO_VERSION + 1 if role == "portfolio" else 0
            while True:
                request = registry_pb.FindApprovedRequest(module_id=role, before_version=cursor)
                refs = self.registry.FindApproved(request, metadata=self.registry_metadata,
                                                  timeout=self._time_left(context, 4)).refs
                for ref in refs:
                    if cursor and ref.version >= cursor:
                        raise InvalidProposal("invalid descending Registry cursor")
                    cursor = ref.version
                    yield ref
                if len(refs) < 32 or cursor == 1:
                    return

        for ref in [generated] if generated is not None else approved_refs():
            if ref.id != role or len(ref.sha256) != 32 or not ref.version:
                raise InvalidProposal("invalid Registry reference")
            if role == "portfolio" and (ref.version != PORTFOLIO_VERSION or ref.sha256 != PORTFOLIO_SHA):
                continue
            version = self.registry.Resolve(registry_pb.ResolveRequest(ref=ref, run_id=run_id),
                                            metadata=self.registry_metadata, timeout=self._time_left(context, 4))
            statuses = (registry_pb.DEVELOPER_APPROVED, registry_pb.AUTO_VERIFIED) if generated else (
                registry_pb.DEVELOPER_APPROVED,)
            if (version.ref != ref or version.status not in statuses
                    or hashlib.sha256(version.yaml).digest() != ref.sha256):
                raise InvalidProposal("Registry reference does not match the admitted document")
            if role == ROLE and not compatible_price_module(yaml.safe_load(version.yaml), ref, tickers):
                continue
            if role == issuer_interest.ROLE and not issuer_interest.compatible(yaml.safe_load(version.yaml), ref):
                continue
            return ref
        return None

    def _interest_entry(self, proposal: InterestPlan, hypothesis, portfolio, run_id, day, cutoff, context):
        ref = self._approved(issuer_interest.ROLE, run_id, context)
        shock = proposal["shock"]
        start = valuation_day(day)
        entry = issuer_interest.build_entry(portfolio, start, shock, ref)
        query = market_pb.SnapshotRequest(history_start=entry["history_start"], simulation_start=start.isoformat(),
                                          observation_as_of=cutoff.isoformat())
        checked = self.market.CheckCoverage(query, metadata=self.probe_metadata, timeout=self._time_left(context, 6))
        if len(checked.snapshot_sha256) != 32 or checked.baselines:
            raise InvalidProposal("invalid empty data snapshot")
        source = "Цитата из карточки" if hypothesis.get("source_ids") else "Условие пользователя"
        entry["assumptions"] = [
            (f"Модель агента: чувствительность процентного дохода {shock['ticker']} "
             "к изменению ставки по кредитному продукту; не переоценка акции."),
            f"{source}: «{shock['evidence']}»",
            ("Параметр модели агента: условный сохранённый средний остаток 1 млн ₽. "
             "Перенос указанного изменения в фактическую ставку: 25%, 50%, 100%. Это шкала чувствительности, не прогноз."),
            ("Модель: средний остаток × изменение годовой ставки. Если период ставки не указан, "
             "модель условно трактует её как годовую. Это масштаб измерения, не прогноз на год. "
             "Объёмы, сроки, фондирование, риски, комиссии и налоги не оцениваются."),
            ("Для оценки банка нужны фактические ставки, объёмы и сроки выдач, стоимость фондирования "
             "и кредитные потери. Для оценки портфеля дополнительно нужна проверенная связь с ценой акции."),
            "Рыночные ряды для нормированной чувствительности не используются. Позиции не переоценивались.",
        ]
        entry["observation_as_of"] = cutoff.isoformat()
        entry["expected_snapshot_sha256"] = checked.snapshot_sha256
        LOG.info("Semantic plan validated: model=issuer_interest; role=%s; generated=%s", issuer_interest.ROLE, ref is None)
        return entry

    def _semantic_entry(self, hypothesis, portfolio, run_id, context):
        if hypothesis.get("kind") == "custom":
            try:
                tanker = parse_tanker_intake(hypothesis["description"])
            except TankerParametersRequired as exc:
                LOG.info("scenario_route run_id=%s stage=preflight outcome=tanker_parameters_required", run_id)
                context.abort(grpc.StatusCode.FAILED_PRECONDITION, PlanningGap(str(exc), guidance="missing_parameter").wire_detail())
            if tanker is not None:
                if tanker.start <= portfolio[2].astimezone(UTC).date():
                    context.abort(grpc.StatusCode.FAILED_PRECONDITION,
                                  "planning_gap:[missing_parameter] Выберите полный месяц после даты снимка портфеля.")
                ref = registry_pb.ModuleRef(id=tanker_flow.MODULE_ID, version=tanker_flow.MODULE_VERSION,
                                            sha256=bytes.fromhex(tanker_flow.MODULE_SHA256))
                try:
                    stored = self.registry.Resolve(registry_pb.ResolveRequest(ref=ref, run_id=run_id),
                                                   metadata=self.registry_metadata, timeout=self._time_left(context, 4))
                except grpc.RpcError as exc:
                    if exc.code() in (grpc.StatusCode.NOT_FOUND, grpc.StatusCode.FAILED_PRECONDITION):
                        context.abort(grpc.StatusCode.FAILED_PRECONDITION,
                                      "planning_gap:[awaiting_module_admission] Условный расчёт потока ожидает допуска точной версии модуля.")
                    context.abort(grpc.StatusCode.UNAVAILABLE, "tanker module registry unavailable")
                if stored.ref != ref or hashlib.sha256(stored.yaml).digest() != ref.sha256:
                    context.abort(grpc.StatusCode.UNAVAILABLE, "invalid tanker module evidence")
                if stored.status != registry_pb.DEVELOPER_APPROVED:
                    context.abort(grpc.StatusCode.FAILED_PRECONDITION,
                                  "planning_gap:[awaiting_module_admission] Условный расчёт потока ожидает допуска точной версии модуля.")
                return tanker_flow.build_tanker_entry(tanker, portfolio)
        day = portfolio[2].astimezone(UTC).date()
        cutoff = day - timedelta(days=1)  # Date-only publications become known the following midnight.

        def compile_plan(proposal):
            if proposal["model"] == "issuer_interest":
                return self._interest_entry(proposal, hypothesis, portfolio, run_id, day, cutoff, context)
            if not set(portfolio[3]) <= set(SLOTS):
                raise PlanningGap("Нет совместимого допущенного контракта оценки для позиций: "
                                  + ", ".join(sorted(set(portfolio[3]) - set(SLOTS))) + ".")
            ratios, notes, replay = {}, [], {}
            for shock in proposal["shocks"]:
                ticker = shock["ticker"]
                if shock["basis"] == "replay":
                    if date.fromisoformat(shock["observation_date"]) > cutoff:
                        raise PlanningGap(f"Закрытие {ticker} ещё не было доступно на дату снимка.")
                    try:
                        move = self.market.EquityCloseMove(market_pb.EquityCloseMoveRequest(ticker=ticker,
                            day=shock["observation_date"], as_of=cutoff.isoformat()), metadata=self.probe_metadata,
                            timeout=self._time_left(context, 5))
                    except grpc.RpcError as exc:
                        if exc.code() in (grpc.StatusCode.INVALID_ARGUMENT, grpc.StatusCode.FAILED_PRECONDITION):
                            raise PlanningGap(f"Нет двух проверенных закрытий MOEX {ticker} на запрошенную дату.") from None
                        raise
                    previous, observed = (date.fromisoformat(d) for d in (move.previous_day, shock["observation_date"]))
                    if previous >= observed or not (move.close > 0 and move.previous_close > 0):
                        raise InvalidProposal("invalid replay observations")
                    ratio = Decimal(str(move.close)) / Decimal(str(move.previous_close))
                    replay[ticker] = {observed: move.close, previous: move.previous_close}
                    limit = Decimal(MAX_PRICE_SHOCK_PCT) / 100
                    if (not 1 - limit <= ratio <= 1 + limit or ratio == 1
                            or (ratio > 1) != (shock["direction"] == "up")):
                        raise PlanningGap(f"Архивное движение {ticker} не подтверждает направление или диапазон сценария.")
                    notes.append(f"Факт из архива MOEX: {ticker}, {move.previous_day} — {move.previous_close} ₽, "
                                 f"{shock['observation_date']} — {move.close} ₽. Повтор движения не доказывает его причину.")
                else:
                    if shock["basis"] == "explicit":
                        move, explicit = Decimal(shock["magnitude"]), True
                    else:
                        if not self.auto_parameters:
                            raise PlanningGap(f"Для {ticker} укажите величину шока: автоподбор параметров выключен.",
                                              guidance="missing_parameter")
                        move, explicit = Decimal(PRICE_SENSITIVITY_PCT[1]), False
                    signed = move if shock["direction"] == "up" else -move
                    ratio = 1 + signed / 100
                    label = ("Условие гипотезы" if hypothesis.get("source_ids") else "Условие пользователя") if explicit else "Параметр модели агента"
                    notes.append(f"{label}: цена {ticker} {signed:+g}%. Цитата: «{shock['evidence']}»")
                ratios[ticker] = ratio
            start = valuation_day(day)
            valuation = self._approved("portfolio", run_id, context)
            if valuation is None:
                raise PlanningGap("В Registry нет допущенного модуля агрегации с совместимым контрактом позиций.")
            price = self._approved(ROLE, run_id, context, tickers=ratios)
            entry = build_entry(portfolio, start, ratios, valuation, price)
            if replay:
                earliest = min(min(marks) for marks in replay.values())
                entry["history_start"] = min(entry["history_start"], earliest.isoformat())
            query = market_pb.SnapshotRequest(history_start=entry["history_start"], simulation_start=start.isoformat(),
                                              observation_as_of=cutoff.isoformat())
            for ticker, marks in replay.items():
                alias, dataset = f"replay_{ticker}", f"moex.close.{ticker}"
                lags = sorted((start - mark_day).days for mark_day in marks)
                entry["base"]["observed"][alias] = {"kind": "number", "unit": "RUB/share"}
                entry["bindings"][alias] = {"dataset": dataset, "unit": "RUB/share", "lags": lags}
                query.bindings[alias].CopyFrom(market_pb.Binding(**entry["bindings"][alias]))
            for ticker, mark in entry["market_baselines"].items():
                query.baselines[ticker].CopyFrom(market_pb.Binding(dataset=mark["dataset"], unit=mark["unit"]))
            try:
                checked = self.market.CheckCoverage(query, metadata=self.probe_metadata, timeout=self._time_left(context, 10))
            except grpc.RpcError as exc:
                if exc.code() == grpc.StatusCode.FAILED_PRECONDITION:
                    missing = []
                    for ticker in sorted(query.baselines):
                        single = market_pb.SnapshotRequest(history_start=query.history_start,
                            simulation_start=query.simulation_start, observation_as_of=query.observation_as_of)
                        single.baselines[ticker].CopyFrom(query.baselines[ticker])
                        try:
                            self.market.CheckCoverage(single, metadata=self.probe_metadata,
                                                      timeout=self._time_left(context, 4))
                        except grpc.RpcError as probe:
                            if probe.code() != grpc.StatusCode.FAILED_PRECONDITION:
                                raise
                            missing.append(query.baselines[ticker].dataset)
                    if not missing and replay:
                        raise PlanningGap("Не удалось привязать оба закрытия к одному архивному снимку: "
                                          + ", ".join(sorted(replay)) + ".") from None
                    if not missing:
                        raise InvalidProposal("coverage changed during planning") from None
                    unpriced = {ticker for ticker, binding in query.baselines.items() if binding.dataset in missing}
                    if unpriced & ratios.keys():
                        raise PlanningGap("На дату снимка нет доступных отметок для: "
                                          + ", ".join(missing) + " (₽ за бумагу, до семи дней).") from None
                    # Independent one-step revaluation: only unshocked positions can be excluded.
                    # No price is imputed to a held position; remove its quantity in both branches.
                    for ticker in unpriced:
                        del query.baselines[ticker]
                        del entry['market_baselines'][ticker]
                        entry['base']['drivers'][f'quantity_{ticker}'] = {'default': 0}
                    entry['unpriced_equities'] = sorted(unpriced)
                    try:
                        checked = self.market.CheckCoverage(query, metadata=self.probe_metadata,
                                                            timeout=self._time_left(context, 10))
                    except grpc.RpcError as partial:
                        if partial.code() == grpc.StatusCode.FAILED_PRECONDITION:
                            raise PlanningGap('Не удалось подтвердить единый снимок даже для частичного расчёта.') from None
                        raise
                else:
                    raise
            if len(checked.snapshot_sha256) != 32 or set(checked.baselines) != set(query.baselines):
                raise InvalidProposal("inconsistent Market Data coverage response")
            if set(checked.exact_lagged_observations) != set(query.bindings):
                raise InvalidProposal("replay audit rows are missing")
            for ticker, expected in replay.items():
                rows = checked.exact_lagged_observations[f"replay_{ticker}"].rows
                if (len(rows) != len(expected) or any(row.dataset != f"moex.close.{ticker}" for row in rows)
                        or {row.day: row.value for row in rows} != {d.isoformat(): v for d, v in expected.items()}):
                    raise InvalidProposal("replay observations changed before they were pinned")
            for ticker, mark in checked.baselines.items():
                mark_day = date.fromisoformat(mark.day)
                if (mark.dataset != query.baselines[ticker].dataset or not 1 <= (start - mark_day).days <= 7
                        or mark_day > cutoff or not 0.01 <= mark.value <= 1e9):
                    raise PlanningGap(f"Нет подходящей отметки {query.baselines[ticker].dataset} "
                                      "в ₽ за бумагу в допустимом диапазоне и дате.")
            delta_range = sensitivity(proposal["shocks"], ratios, checked.baselines, portfolio[3])
            rendered_tickers = ", ".join(sorted(ratios))
            # Accepted plans explain only the compiled parameters; model prose may contain
            # illustrative weights or amounts that are not observations or engine results.
            entry["assumptions"] = [
                (f"Модель агента: однократное изменение цены {rendered_tickers}. "
                 "Стоимость каждой позиции — проверенная начальная цена с применённым шоком × количество бумаг."),
                (f"Горизонт: одна условная переоценка ({start}), не прогноз цены на эту дату. "
                 "Количество бумаг и остальные цены фиксированы; косвенные эффекты не моделируются."),
                (f"Market Data: проверены последние отметки в ₽ за бумагу для {len(checked.baselines)} позиций "
                 f"с публикацией до {cutoff} включительно; один снимок для базы и стресса."),
                *notes,
            ]
            if delta_range:
                entry["assumptions"].append(delta_range)
            entry["observation_as_of"] = cutoff.isoformat()
            entry["expected_snapshot_sha256"] = checked.snapshot_sha256
            LOG.info("Semantic plan validated: model=direct_price; roles=%s,%s; marks=%d; generated=%s",
                     valuation.id, ROLE, len(checked.baselines), price is None)
            return entry

        try:
            # Only deterministic validation/preflight feedback can trigger a revision.
            # RPC failures and inconsistent data are not an invitation to change the model.
            feedback = None
            for attempt in range(2):
                stage = "proposal_validation"
                try:
                    proposal = self.planner.propose(hypothesis, portfolio[3], day,
                        self._time_left(context, 30 if feedback else 85), feedback=feedback)
                    if proposal["model"] != "unavailable":
                        stage = "preflight"
                        return compile_plan(proposal)
                except (PlanningGap, InvalidProposal) as exc:
                    if attempt or (stage == "preflight" and isinstance(exc, InvalidProposal)):
                        raise
                    feedback = {"stage": stage, "reason": str(exc)[:1000]}
                    LOG.info("Revising semantic plan after %s", stage)
                    continue
                # No executable contract: generating code here would invent the economic model.
                LOG.info("scenario_route run_id=%s stage=planning outcome=no_executable_contract", run_id)
                reason = (f"Интерпретация агента: {proposal['event']} Фактор: {proposal['factor']} "
                          f"Предложенная модель: {proposal['effect']} Не хватает: "
                          f"{proposal['missing_link']} Границы оценки: {proposal['limitations']}")
                if feedback is not None and feedback["stage"] == "preflight":
                    reason += f" Проверка первого плана: {feedback['reason']}"
                raise PlanningGap(reason)
        except PlanningGap as exc:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, exc.wire_detail())
        except grpc.RpcError as exc:
            if exc.code() == grpc.StatusCode.UNAVAILABLE and exc.details() in (
                'market_data_recovery_pending', 'market_data_recovery_failed',
            ):
                context.abort(exc.code(), exc.details())
            context.abort(grpc.StatusCode.DEADLINE_EXCEEDED if exc.code() == grpc.StatusCode.DEADLINE_EXCEEDED
                          else grpc.StatusCode.UNAVAILABLE, "planning dependency unavailable")
        except InvalidProposal as exc:
            LOG.warning("Semantic plan rejected: %s", exc)  # Only controlled validation messages.
            context.abort(grpc.StatusCode.UNAVAILABLE, "invalid semantic proposal")
        except (URLError, OSError, ArithmeticError, yaml.YAMLError, ValueError) as exc:
            LOG.warning("Semantic planning unavailable (%s)", type(exc).__name__)
            context.abort(grpc.StatusCode.UNAVAILABLE, "semantic planner unavailable")

    @staticmethod
    def _nonportfolio_plan(request, run_id, portfolio, *, title, source, assumptions, uncovered, **outcome):
        return report_pb.PlannedScenario(comparison=report_pb.ComparisonRequest(context=report_pb.ReportContext(
            run_id=run_id, scenario_id=f"custom-{run_id}", title=title, source=source, assumptions=assumptions,
            portfolio_snapshot_id=portfolio[0], portfolio_sha256=request.portfolio_sha256,
            selection_reason=request.custom_description)),
            non_portfolio_plan=report_pb.NonPortfolioPlan(no_module=True,
                uncovered_effects=[report_pb.PORTFOLIO_VALUATION, uncovered], **outcome))

    def _tanker_parameter_sweep(self, request, run_id, portfolio):
        return self._nonportfolio_plan(request, run_id, portfolio, title="Чувствительность танкерного потока через Ормуз",
            source="Условие пользователя и иллюстративная сетка Scenario Agent",
            uncovered=report_pb.ABSOLUTE_TANKER_FLOW,
            assumptions=["Из текста: пролив открыт; окно — один месяц; прочие суда не затронуты.",
                         "Допущение агента: 25%, 50%, 75% базового танкерного объёма затронуты.",
                         "Допущение агента: после замещения отменено 10%, 25%, 50% затронутого объёма.",
                         "Потеря как доля от базы = затронутая доля × доля отмен внутри неё.",
                         ("Это сетка чувствительности, не прогноз или оценка вероятности. "
                          "Базовый поток в баррелях и стоимость портфеля не оценивались.")],
            tanker_sensitivity=report_pb.TankerSensitivityInputs(months=1,
                affected_pct_of_baseline=[25, 50, 75], cancelled_pct_of_affected_after_replacement=[10, 25, 50],
                horizon_basis=report_pb.SUPPLIED_IN_TEXT, grid_basis=report_pb.AGENT_ILLUSTRATIVE,
                grid_version="hormuz_insurance_grid_v1"))

    def _gulf_premium_sensitivity(self, request, run_id, portfolio):
        return self._nonportfolio_plan(request, run_id, portfolio, title="Чувствительность страховой премии в Персидском заливе",
            source="Направление ставки — из текста, масштаб — иллюстративная сетка Scenario Agent",
            uncovered=report_pb.EXPORT_VOLUMES,
            assumptions=[("Из текста: страховые ставки для судов в Персидском заливе снижаются; "
                          "ограничения на экспорт иранской нефти остаются."),
                         "Иллюстративные входы: 1 млн единиц страховой стоимости, снижение ставки на 5, 10 или 25 б. п.",
                         "Экономия = страховая стоимость × снижение ставки. Стоимость и состав покрытия фиксированы.",
                         ("Результат на одно начисление премии при неизменной базе. "
                          "Каждая точка применима, только если исходная ставка не ниже выбранного снижения."),
                         "Это не прогноз ставок, объёмов экспорта или стоимости портфеля."],
            fixed_base_cost=report_pb.FixedBaseCostInputs(channel="gulf_marine_insurance", exposure_units=1_000_000,
                rate_decrease_bps=[5, 10, 25], exposure_basis=report_pb.AGENT_ILLUSTRATIVE,
                rate_basis=report_pb.AGENT_ILLUSTRATIVE, grid_version="gulf_premium_grid_v1"))

    def _scoped_quantity_sensitivity(self, request, run_id, portfolio, channel):
        months, relative_end, relative_start = 3, "", ""
        if channel == pb.BOSPORUS_OIL_TANKER_FLOW:
            title = "Чувствительность нефтетанкерного потока через Босфор"
            uncovered = report_pb.ABSOLUTE_TRANSIT_VOLUME
            grid, version = [5, 15, 30], "bosporus_cargo_grid_v1"
            assumptions = [
                "Из текста: три месяца ограничений для нефтяных танкеров; контейнерные перевозки без новых ограничений.",
                "Деноминатор: ожидаемый без меры объём груза нефтяных танкеров через Босфор за те же три месяца.",
                "Иллюстративные потери: 5%, 15%, 30% этого объёма. Результат — не потеря пропускной способности.",
                "Абсолютный поток, глобальное предложение нефти и стоимость портфеля не оценивались.",
            ]
        elif channel == pb.OPEC_PLUS_QUOTA_REDUCTION:
            title = "Снижение квот ОПЕК+ через месяц после смягчения санкций"
            uncovered = report_pb.ACTUAL_CRUDE_OUTPUT
            grid, version = [1, 3, 5], "opec_plus_quota_grid_v1"
            months, relative_start = 0, "one_month_after_relief"
            assumptions = [
                "Из текста: сначала США смягчают нефтяные санкции против Венесуэлы; затем через месяц ОПЕК+ снижает квоты.",
                "Указанное позднее решение не уменьшает квоты в первом месяце. Объём венесуэльского экспорта не выведен из смягчения санкций.",
                "Иллюстративно: сокращение на 1%, 3% или 5% прежней суммарной квоты затронутой группы ОПЕК+.",
                "Квота не равна фактической добыче; объёмы двух этапов не складываются, стоимость портфеля не оценивалась.",
            ]
        elif channel == pb.EU_RUSSIAN_LNG_CONTRACT_ELIGIBILITY:
            title = "Новые и действующие контракты ЕС на российский СПГ"
            uncovered = report_pb.ACTUAL_LNG_DELIVERIES
            grid, version = [25, 50, 75], "eu_russian_lng_contract_grid_v1"
            months, relative_end = 0, "end_of_next_winter"
            assumptions = [
                "Из текста: новые контракты запрещены, действующие допускаются к исполнению до конца следующей зимы.",
                "База сравнения — число иначе допустимых новых и действующих контрактов в рассматриваемой группе, не тоннаж.",
                "Иллюстративно: новые контракты составляют 25%, 50% или 75% группы; остальные уже действуют.",
                ("Показан эффект этого правила на допустимость, не оценка поставок или цены СПГ. "
                 "Календарную дату конца зимы и режим после неё не предполагаем."),
            ]
        elif channel == pb.PANAMA_CONTRACT_RETURN_ELIGIBILITY:
            title = "Возврат рейсов в Панамский канал: задержка из-за контрактов"
            uncovered = report_pb.ACTUAL_VOYAGE_RETURNS
            grid, version = [25, 50, 75], "panama_contract_grid_v1"
            assumptions = [
                "Из текста: ограничения канала сняты, но контракты на обходные рейсы действуют ещё квартал.",
                "Деноминатор: перенаправленные рейсы, которые иначе могли бы вернуться за этот квартал; каждый рейс один раз.",
                "Иллюстративные доли рейсов, заблокированных именно контрактом: 25%, 50%, 75%.",
                "Отсутствие договорного барьера не означает фактический возврат. График после истечения контрактов не оценивался.",
            ]
        else:
            raise ValueError("unsupported scoped quantity channel")
        return self._nonportfolio_plan(request, run_id, portfolio, title=title, uncovered=uncovered,
            source="Окно и группа — из текста, доли — иллюстративная сетка Scenario Agent",
            assumptions=assumptions, scoped_quantity=report_pb.ScopedQuantityInputs(channel=channel, months=months,
                relative_end=relative_end, relative_start=relative_start,
                restricted_pct=grid, period_basis=report_pb.SUPPLIED_IN_TEXT, share_basis=report_pb.AGENT_ILLUSTRATIVE,
                grid_version=version))

    def _trade_cohort_plan(self, request, run_id, portfolio, binding):
        channel, title, denominator, first, second, exclusions = binding
        rates = [1, 3, 5] if channel == "ELECTRONICS_TARIFF_SAVINGS" else [20, 50, 80]
        return self._nonportfolio_plan(request, run_id, portfolio, title=title, uncovered=report_pb.OTHER_EVENT_CHANNELS,
            source="Канал из гипотезы; значения параметров — иллюстративная сетка агента",
            assumptions=[f"База: {denominator}.", f"Первая ось: {first}; 25%, 50%, 75%.",
                         f"Вторая ось: {second}; {', '.join(map(str, rates))} (проценты или п. п. согласно названию оси).",
                         exclusions, "Результат — доля эталонной базы при заданных допущениях, не наблюдение и не прогноз."],
            cohort_sensitivity=report_pb.CohortSensitivityInputs(channel=pb.CohortChannel.Value(channel),
                cohort_share_pct=[25, 50, 75], within_cohort_pct=rates, grid_basis=report_pb.AGENT_ILLUSTRATIVE,
                grid_version="trade_cohort_v1", denominator=denominator, first_axis=first, second_axis=second))

    def _gas_capacity_plan(self, request, run_id, portfolio, context):
        cutoff = (portfolio[2].astimezone(UTC).date() - timedelta(days=1)).isoformat()
        if self.market is None:
            context.abort(grpc.StatusCode.UNAVAILABLE, "reference dependency unavailable")
        try:
            reference = self.market.ReferenceCapacity(market_pb.ReferenceCapacityRequest(
                dataset=MAGHREB_DATASET, as_of=cutoff), metadata=self.probe_metadata,
                timeout=self._time_left(context, 5))
        except grpc.RpcError as exc:
            if exc.code() == grpc.StatusCode.UNAVAILABLE and exc.details() == "market_data_recovery_pending":
                context.abort(exc.code(), exc.details())
            explanation = {
                "reference_unconfigured": "В Market Data не настроен поиск SearXNG.",
                "reference_failed": "SearXNG и проверка не подтвердили обе редакции мощности EIA.",
                "reference_after_cutoff": f"Проверенные редакции EIA недоступны на дату среза {cutoff}.",
            }.get(exc.details())
            if exc.code() == grpc.StatusCode.FAILED_PRECONDITION and explanation:
                context.abort(exc.code(), "planning_gap:" + explanation)
            context.abort(grpc.StatusCode.UNAVAILABLE, "reference dependency unavailable")
        if reference.dataset != MAGHREB_DATASET or reference.as_of != cutoff:
            context.abort(grpc.StatusCode.UNAVAILABLE, "invalid capacity reference")
        return self._nonportfolio_plan(request, run_id, portfolio, title="Пропускная способность газопровода через Марокко",
            source="EIA Country Analysis Brief: Algeria, две опубликованные редакции",
            uncovered=report_pb.ACTUAL_GAS_DELIVERIES,
            assumptions=["Первые шесть месяцев — 6/12 года, загрузка — 50% опубликованной мощности.",
                         "Значения EIA расходятся. Это два технических ориентира, не прогноз фактических поставок.",
                         "Направление — из Алжира через Марокко. Реверс и стоимость портфеля не оценивались."],
            gas_capacity=report_pb.TechnicalGasCapacityInputs(rated_capacity_bcf_per_year=reference,
                months=6, utilization_pct=50, operating_condition_basis=report_pb.SUPPLIED_IN_TEXT,
                rating_basis=report_pb.VERIFIED_REFERENCE))

    def _conditional_translation(self, request, run_id, portfolio, context, *, hypothesis=None):
        """Compile an intact hypothesis to a reviewed normalized effect, not a new event."""
        description = hypothesis["description"] if hypothesis else request.custom_description
        event_context = hypothesis.get("event_context", "") if hypothesis else ""
        original_title = hypothesis["title"] if hypothesis else ""
        text = f"{original_title} {description} {event_context}".casefold().replace("ё", "е")
        # A percentage in a recommendation's source narrative is not an explicitly requested shock.
        if not hypothesis and re.search(r"\d\s*(?:%|п\.\s*п\.|б\.\s*п\.|процент|базисн)", text):
            return None
        def contains(*terms):
            return all(term in text for term in terms)

        choices = []
        if (contains("антициклическ", "надбавк", "капитал")
                and re.search(r"повыш|увелич|поднят", text)
                and not re.search(r"не\s+(?:будет\s+)?(?:повыш|увелич|подним)|отказ\w*\s+от\s+повыш", text)):
            choices.append((pb.BANK_CAPITAL_BUFFER, "Чувствительность запаса банковского капитала",
                "Рост надбавки сравнивается с сохранением уровня при неизменных капитале и активах, взвешенных по риску.",
                "Сетка агента: 25, 50, 100 б. п. повышения. Это не размеры решения ЦБ и не фактические показатели банков."))
        if (contains("спг", "россий", "контракт") and ("евросоюз" in text or re.search(r"\bес\b", text))
                and re.search(r"запрет|огранич", text)
                and not re.search(r"(?:отмен\w*|снима\w*)\s+(?:все\s+)?(?:запрет|огранич)|не\s+(?:ввод|расшир)", text)):
            choices.append((pb.LNG_REPLACEMENT_MARGIN, "Чувствительность поступлений от замещения поставок СПГ",
                "Считается только группа контрактов, на которую распространяется мера из текста. База: полное сохранение положительной маржи после доставки.",
                "Сетка агента: замещено 25%, 50%, 75% или 100% затронутого объёма при одинаковой марже на единицу на обоих маршрутах. Тоннаж и маржа НОВАТЭКа неизвестны."))
        if re.search(r"\bиран(?:а|е|ом|ский|ского)?\b", text) and re.search(r"(?:смен|уход|отставк|покида)\w*", text) and re.search(r"руковод|лидер|власт", text):
            choices.append((pb.BRENT_PRICE_INDEX, "Отдельный условный стресс Brent — не прогноз события",
                "Проверяем двустороннюю чувствительность индекса цены Brent. Направление и размер реакции на исходное событие не установлены.",
                "Сетка агента: −10%, −5%, +5%, +10%. База индекса — 100; историческая котировка или оценка вероятности не подставлялись."))
        if (("диас-канел" in text or "диас канел" in text)
                and re.search(r"уход|покида|отставк|смен", text)):
            choices.append((pb.CONTRACT_PAYMENT, "Отдельная чувствительность платежей по условному контракту",
                "Тестируется условная оплата контракта, а не наблюдаемая экспозиция к Кубе. Ни одному эмитенту контракт не приписывается.",
                "Сетка агента: оплачено 50%, 75% или 100%. Цена и предусмотренный договором объём фиксированы. Связь со сменой руководства не установлена."))
        if len(choices) != 1:
            return None
        if not self.auto_parameters:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, PlanningGap(
                "Для условного расчёта не заданы параметры; автоподбор выключен.", guidance="missing_parameter").wire_detail())
        channel, title, policy, grid = choices[0]
        prepared = report_pb.PlannedScenario(comparison=report_pb.ComparisonRequest(context=report_pb.ReportContext(
            run_id=run_id, scenario_id=request.scenario_id or f"custom-{run_id}", title=title,
            portfolio_snapshot_id=portfolio[0], portfolio_sha256=request.portfolio_sha256, selection_reason=description,
            selected_recommendation_json=request.recommendation_json, source_ids=hypothesis["source_ids"] if hypothesis else [],
            source="Условный расчёт по исходной гипотезе", assumptions=[policy, grid,
                "Результат не является прогнозом, оценкой рыночной реакции или переоценкой портфеля.",
                *([f"Исходная карточка: {original_title}"] if hypothesis else []),
                *([f"Исходный контекст карточки: {event_context}"] if event_context else [])])),
            non_portfolio_plan=report_pb.NonPortfolioPlan(no_module=True,
                uncovered_effects=[report_pb.PORTFOLIO_VALUATION, report_pb.OTHER_EVENT_CHANNELS],
                conditional_metric=report_pb.ConditionalMetricInputs(channel=channel, evidence=description,
                    basis=report_pb.AGENT_ILLUSTRATIVE)))
        return prepared

    def _comparison_request(self, request, run_id, context, *, ready_only=False):
        portfolio, entries = self._load(context)
        if (bool(request.scenario_id) == bool(request.custom_description)
                or (request.recommendation_json and not request.scenario_id)):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected one scenario input")
        if request.portfolio_snapshot_id != portfolio[0]:
            context.abort(grpc.StatusCode.NOT_FOUND, "scenario not vetted for this portfolio")
        if len(request.portfolio_sha256) != 32:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "portfolio SHA-256 required")
        if not hmac.compare_digest(request.portfolio_sha256.hex(), portfolio[1]):
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "portfolio_snapshot_changed")
        scenario_id = request.scenario_id
        if request.end_date and (request.custom_description or request.recommendation_json or scenario_id.startswith('rec-')):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, 'scenario_horizon_unavailable')
        plan_assumptions = ()
        if request.custom_description:
            description = request.custom_description
            if len(description) > 1000 or description != description.strip():
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid custom scenario description")
            if " ".join(description.split()) == STATED_TRANSFER_HYPOTHESIS:
                # Explicit outcome in this exact pilot, not an observed transaction or financial simulation.
                return self._nonportfolio_plan(request, run_id, portfolio, title="Переводы до приостановки решения",
                    source="Прямо заданное условие пользовательской гипотезы", uncovered=report_pb.MARKET_REACTION,
                    assumptions=["За неделю до приостановки решения в гипотезе не проведено ни одного перевода.",
                                 "Это условие, а не наблюдение. Реакция рынка и стоимость портфеля не оценивались."],
                    stated_transfers=report_pb.StatedTransferInputs(days_before_suspension=7, completed_transfers=0,
                        basis=report_pb.SUPPLIED_IN_TEXT)), {}
            if self.auto_parameters and " ".join(description.split()) == tanker_flow.HORMUZ_INSURANCE:
                return self._tanker_parameter_sweep(request, run_id, portfolio), {}
            normalized = " ".join(description.split())
            if normalized in TRADE_COHORTS:
                if not self.auto_parameters:
                    context.abort(grpc.StatusCode.FAILED_PRECONDITION, PlanningGap(
                        "Нужны параметры торговой группы: автоподбор выключен.", guidance="missing_parameter").wire_detail())
                return self._trade_cohort_plan(request, run_id, portfolio, TRADE_COHORTS[normalized]), {}
            channel = next((value for pattern, value in ((BOSPORUS_RESTRICTION, pb.BOSPORUS_OIL_TANKER_FLOW),
                            (PANAMA_CONTRACTS, pb.PANAMA_CONTRACT_RETURN_ELIGIBILITY),
                            (EU_LNG_CONTRACTS, pb.EU_RUSSIAN_LNG_CONTRACT_ELIGIBILITY),
                            (OPEC_QUOTA_SEQUENCE, pb.OPEC_PLUS_QUOTA_REDUCTION)) if pattern.fullmatch(normalized)), None)
            if channel is not None:
                if not self.auto_parameters:
                    context.abort(grpc.StatusCode.FAILED_PRECONDITION, PlanningGap(
                        "Укажите долю затронутой группы: автоподбор параметров выключен.",
                        guidance="missing_parameter").wire_detail())
                return self._scoped_quantity_sensitivity(request, run_id, portfolio, channel), {}
            if GULF_PREMIUM.fullmatch(normalized):
                if not self.auto_parameters:
                    context.abort(grpc.StatusCode.FAILED_PRECONDITION, PlanningGap(
                        "Для оценки страховой премии нужны страховая стоимость и снижение ставки. Автоподбор выключен.",
                        guidance="missing_parameter").wire_detail())
                return self._gulf_premium_sensitivity(request, run_id, portfolio), {}
            if " ".join(description.split()) == MAGHREB_HYPOTHESIS:
                return self._gas_capacity_plan(request, run_id, portfolio, context), {}
            conditional = self._conditional_translation(request, run_id, portfolio, context)
            if conditional is not None:
                return conditional, {}
            if self.planner:
                hypothesis = {"title": "Свой сценарий", "description": description, "source_ids": [],
                              "assumptions": [], "kind": "custom"}
                entry = {**self._semantic_entry(hypothesis, portfolio, run_id, context),
                         "title": hypothesis["title"], "description": description, "source_ids": [],
                         "source": "Пользовательская гипотеза; не подтверждённое событие"}
            else:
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
            entry = entries.get(scenario_id)  # Only the plan pinned to this exact hypothesis is reusable.
            if entry is None:
                event_context = hypothesis.get("event_context", "")
                if not isinstance(event_context, str):
                    context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid recommendation context")
                conditional = self._conditional_translation(request, run_id, portfolio, context,
                    hypothesis={**provenance, "event_context": event_context})
                if conditional is not None:
                    return conditional, {}
            if entry is not None:
                pass
            elif ready_only:
                try:
                    entry = _direct_recommendation_plan(hypothesis, entries, portfolio)
                except (TypeError, ValueError, KeyError, ArithmeticError, RecursionError):
                    entry = None
                if entry is None:
                    context.abort(grpc.StatusCode.FAILED_PRECONDITION, 'module_preparation_required')
            elif self.planner:
                entry = self._semantic_entry(hypothesis, portfolio, run_id, context)
            else:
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
            start, end, bindings, modules, base, stress_drivers, latest, missing, history_start = _prepare(entry, portfolio)
            assumptions = list(entry.get("assumptions", []))
            if request.end_date:
                allowed = _selectable_end_dates(scenario_id, entry, start, end, base, missing)
                if request.end_date not in allowed:
                    context.abort(grpc.StatusCode.INVALID_ARGUMENT, 'scenario_horizon_unavailable')
                if request.end_date != end.isoformat():
                    timeline = {**base['timeline'], 'end': request.end_date}
                    if timeline.get('sessions') is not None:
                        timeline['sessions'] = [day for day in timeline['sessions'] if day <= request.end_date]
                    base = {**base, 'timeline': timeline, 'drivers': _shorten_drivers(base['drivers'], request.end_date)}
                    stress_drivers = _shorten_drivers(stress_drivers, request.end_date)
                    assumptions.append(f'Дата окончания выбрана пользователем: {request.end_date}.')
            if entry.get("observation_as_of") and request.recommendation_json:
                assumptions = [f"Допущение в исходной карточке: {item}" for item in assumptions]
                assumptions.extend(plan_assumptions)
            else:
                assumptions.extend(f"Допущение расчётного плана: {item}" for item in plan_assumptions
                                   if item not in assumptions)
            issuer_scope = entry.get("issuer_interest")
            tanker_scope = entry.get("tanker_flow")
            quantities, unmodeled = _scenario_holdings(entry, portfolio)
            if issuer_scope or tanker_scope:
                quantities, unmodeled = {}, (*quantities, *unmodeled)
            elif unmodeled:
                unpriced = set(entry.get('unpriced_equities', ()))
                bonds_outside = [ticker for ticker in unmodeled if ticker not in unpriced]
                if unpriced:
                    assumptions.append('Нет пригодных котировок на дату оценки; исключены из обеих веток: '
                                       + ', '.join(sorted(unpriced)) + '.')
                if bonds_outside:
                    assumptions.append('Облигации не входят в базовую и стрессовую оценки: '
                                       + ', '.join(bonds_outside) + '.')
            snapshot_sha = entry.get('expected_snapshot_sha256', b'')
            if entry.get('observation_as_of') and not snapshot_sha:
                try:
                    snapshot_sha = self._prepared_market_snapshot(entry, start, bindings, latest, context)
                except (grpc.RpcError, ValueError):
                    context.abort(grpc.StatusCode.UNAVAILABLE, 'prepared market snapshot unavailable')
            market = report_pb.MarketInputs(history_start=history_start.isoformat(), bindings=bindings,
                observation_as_of=entry.get("observation_as_of", ""), expected_snapshot_sha256=snapshot_sha)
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
            if issuer_scope:
                comparison.context.issuer_interest.CopyFrom(pb.IssuerInterestScope(**issuer_scope))
            if tanker_scope:
                comparison.context.tanker_flow.CopyFrom(pb.TankerFlowScope(**tanker_scope))
                comparison.ClearField("market_inputs")
                comparison.base.snapshot_json = _json_bytes({"schema_version": "1", "version": "hypothetical-assumptions",
                    "cutoff": f"{history_start}T00:00:00Z", "series": {}})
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
        if request.ready_only and request.selection.custom_description:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "module_preparation_required")
        comparison, missing = self._comparison_request(request.selection, run_id, context, ready_only=request.ready_only)
        if isinstance(comparison, report_pb.PlannedScenario):
            return comparison
        LOG.info("scenario_route run_id=%s stage=preflight outcome=validated missing_modules=%s ready_only=%s",
                 run_id, ",".join(sorted(missing)) or "none", request.ready_only)
        if missing and request.ready_only:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "module_preparation_required")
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
        if comparison.market_inputs.observation_as_of and generated:
            for item in generated:
                tickers = {name.removeprefix("asset_price_") for name in missing[item.ref.id]["outputs"]}
                try:
                    admitted = self._approved(item.ref.id, run_id, context, tickers=tickers, generated=item.ref)
                except (grpc.RpcError, yaml.YAMLError, InvalidProposal):
                    context.abort(grpc.StatusCode.UNAVAILABLE, "could not confirm admission for the new module")
                if admitted is None:
                    context.abort(grpc.StatusCode.FAILED_PRECONDITION, "module_review_failed")
        if generated:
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
        def build(feedback):
            max_version = 2_147_483_647
            for _ in range(2):
                version = 1 + randbelow(max_version if feedback is None else max_version - 1)
                if feedback is not None and version >= feedback.rejected_ref.version:
                    version += 1
                job = build_pb.BuildRequest(origin_run_id=run_id, module_id=module_id,
                    version=version, requirements=contract["requirements"], outputs=contract.get("outputs", []),
                    contributions=contract.get("contributions", []), scope=scope, review_feedback=feedback)
                try:
                    LOG.info("scenario_route run_id=%s stage=builder module=%s version=%s", run_id, module_id, version)
                    ref = self.builder.Build(job, metadata=self.builder_metadata, timeout=self._time_left(context, 260))
                except grpc.RpcError as exc:
                    if exc.code() == grpc.StatusCode.ALREADY_EXISTS:
                        continue
                    LOG.warning("Module role %s build failed: %s", module_id, exc.code().name)
                    if exc.code() == grpc.StatusCode.RESOURCE_EXHAUSTED:
                        context.abort(grpc.StatusCode.UNAVAILABLE, "module_preparation_rate_limited")
                    context.abort(exc.code(), "module build failed")
                if ref.id != job.module_id or ref.version != job.version or len(ref.sha256) != 32:
                    context.abort(grpc.StatusCode.INTERNAL, "Builder returned a different module reference")
                return ref
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "could not allocate a module version")

        feedback = None
        for attempt in range(2):
            ref = build(feedback)
            try:
                receipt = self.review.Review(review_pb.ReviewRequest(ref=ref), metadata=self.review_metadata,
                                             timeout=self._time_left(context, 155))
            except grpc.RpcError as exc:
                LOG.warning("Module role %s review unavailable: %s", module_id, exc.code().name)
                if exc.code() == grpc.StatusCode.RESOURCE_EXHAUSTED:
                    context.abort(grpc.StatusCode.UNAVAILABLE, "module_preparation_rate_limited")
                context.abort(exc.code(), "module review unavailable")
            if receipt.outcome == registry_pb.PASSED and receipt.review_id:
                return report_pb.ModuleQualification(ref=ref, review_id=receipt.review_id)
            if (attempt or receipt.outcome != registry_pb.FAILED or not 1 <= len(receipt.review_id) <= 128
                    or not receipt.review_id.isprintable() or not receipt.review_id.strip()
                    or not 1 <= len(receipt.repair_hint) <= 1000 or not receipt.repair_hint.isprintable()
                    or not receipt.repair_hint.strip()):
                break
            feedback = build_pb.ReviewFeedback(rejected_ref=ref, review_id=receipt.review_id, hint=receipt.repair_hint)
            LOG.info("Rebuilding module role %s after recorded review failure", module_id)
        LOG.warning("Module role %s did not pass review", module_id)
        context.abort(grpc.StatusCode.FAILED_PRECONDITION, "module_review_failed")

    def RunScenario(self, request, context):
        self._authorize(context, self.gateway_auth)
        if self.comparison is None:
            context.abort(grpc.StatusCode.UNIMPLEMENTED, "use Simulation Service ScenarioRunner")
        comparison, missing = self._comparison_request(request, str(uuid4()), context)
        if missing or isinstance(comparison, report_pb.PlannedScenario):
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "use Simulation Service ScenarioRunner for this plan")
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
        planner, registry = None, None
        registry_token = os.getenv("REGISTRY_COORDINATOR_TOKEN") or None
        if model := os.getenv("SCENARIO_PLANNER_MODEL"):
            planner = SemanticPlanner(os.getenv("SCENARIO_PLANNER_LLM_URL", "http://llm-gateway:8080/v1"), model)
            registry_channel = stack.enter_context(grpc.insecure_channel(os.getenv("REGISTRY_TARGET", "module-registry:50051")))
            registry = registry_rpc.ModuleRegistryStub(registry_channel)
        agent = ScenarioAgent(comparison, portfolio,
                              Path(os.environ["SCENARIO_MANIFEST_PATH"]), os.environ["SCENARIO_AGENT_GATEWAY_TOKEN"],
                              os.getenv("SIMULATION_AGENT_TOKEN"), market=market_rpc.MarketDataStub(market),
                              probe_token=os.environ["MARKET_DATA_PROBE_TOKEN"], plan_token=plan_token,
                              builder=builder, builder_token=builder_token or None,
                              review=review, review_token=review_token or None, planner=planner, registry=registry,
                              registry_token=registry_token)
        server = create_server(agent)
        server.add_insecure_port("0.0.0.0:50053")
        server.start()
        server.wait_for_termination()


if __name__ == "__main__":
    main()
