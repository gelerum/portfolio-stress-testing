import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import URLError

import grpc
import issuer_interest
import pytest
from price_level import (
    PORTFOLIO_SHA,
    PORTFOLIO_VERSION,
    build_entry,
    compatible_price_module,
    sensitivity,
    valuation_day,
)
from scenario_workflow import ScenarioAgent, _prepare, market_pb, registry_pb
from semantic_planner import (
    InvalidProposal,
    PlanningGap,
    SemanticPlanner,
    _strict_json,
    explicit_equity_condition,
    validate,
)
from tanker_flow_intake import HORMUZ_INSURANCE, PARAMETER_EXAMPLE

DAY = date(2026, 11, 28)
POSITIONS = {"SBER": Decimal(25), "YDEX": Decimal(12)}


@pytest.mark.parametrize(('text', 'direction'), [('Сбер упал в цене на 7%.', 'down'),
    ('Акции Сбера выросли на 7%.', 'up'), ('SBER снизился в цене на 7%.', 'down'),
    ('Сбер упал на 7%', 'down'), ('SBER упал на 7%', 'down')])
def test_undated_free_text_shock_does_not_need_llm(monkeypatch, text, direction):
    gateway = Mock(side_effect=AssertionError('LLM must not be called for a literal shock'))
    monkeypatch.setattr('semantic_planner.urlopen', gateway)
    proposal = SemanticPlanner('http://llm.invalid', 'test').propose({'description': text}, POSITIONS, DAY, 5)
    assert proposal['shocks'] == [{"ticker": "SBER", "basis": "explicit", "evidence": text.rstrip('.'),
                                   "direction": direction, "magnitude": Decimal(7)}]


@pytest.mark.parametrize('text', ['Сбер вчера упал в цене на 7%.', 'Сбер не упал в цене на 7%.',
    'Прибыль Сбера упала на 7%.', 'Привилегированные акции Сбера упали на 7%.',
    'Сбер упал в цене на 7%, а Яндекс вырос на 3%.', 'Сбер упал на 7% 27.11.2026.'])
def test_literal_equity_shock_does_not_override_ambiguous_or_historical_input(text):
    assert explicit_equity_condition({'description': text}, POSITIONS, DAY) is None
    assert explicit_equity_condition({'description': 'Сбер упал в цене на 7%.', 'source_ids': ['news']}, POSITIONS, DAY) is None
STRESS_CASES = [(int(n), text) for n, text in re.findall(
    r"(?m)^([0-9]{1,2})\. (.+)$",
    (Path(__file__).resolve().parents[2] / "docs/stage-3/geopolitical-stress-scenarios.md").read_text(encoding="utf-8"),
)]


def proposal(evidence, *, ticker="YDEX", magnitude=7, direction="down", basis="explicit", observed=""):
    shock = {"ticker": ticker, "basis": basis, "direction": direction, "evidence": evidence}
    if basis in ("explicit", "rate_pp"):
        shock["magnitude"] = magnitude
    if basis == "replay":
        shock["observation_date"] = observed
    plan = {"event": "Условие экспозиции.", "factor": "Цена акции.",
            "effect": "Условная оценка.", "limitations": "Не прогноз."}
    if basis == "rate_pp":
        return {**plan, "model": "issuer_interest", "shock": shock,
                "missing_link": "Неизвестны фактические объёмы и цена акции."}
    return {**plan, "model": "direct_price", "shocks": [shock]}


def test_ordinary_text_and_direct_conditional_price():
    quote = "акции Яндекса подешевеют на 7 процентов"
    hypothesis = {"title": "Свой сценарий", "description": f"Какую часть потерь я увижу, если {quote}?"}
    plan = proposal(quote)
    assert validate(plan, hypothesis, POSITIONS, DAY) is plan
    with pytest.raises(PlanningGap, match="изменение цены конкретной бумаги"):
        validate(proposal(quote, ticker="SBER"), hypothesis, POSITIONS, DAY)
    for altered in (proposal(quote, magnitude=8), proposal(quote, direction="up"), proposal(quote + " сегодня")):
        with pytest.raises(InvalidProposal):
            validate(altered, hypothesis, POSITIONS, DAY)


@pytest.mark.parametrize("number,text", STRESS_CASES, ids=[str(n) for n, _ in STRESS_CASES])
def test_geopolitical_news_is_not_an_authorized_equity_shock(number, text):
    # The 15 inputs describe events and constraints, not a quoted change of a held stock price.
    assert [n for n, _ in STRESS_CASES] == list(range(1, 16))
    hypothesis = {"title": "Свой сценарий", "description": text}
    assert explicit_equity_condition(hypothesis, POSITIONS, DAY) is None
    with pytest.raises((PlanningGap, InvalidProposal)):
        validate(proposal(text, ticker="SBER", basis="qualitative", direction="down"),
                 hypothesis, POSITIONS, DAY)
    with pytest.raises((PlanningGap, InvalidProposal)):
        validate(proposal(text, ticker="SBER", magnitude=10, direction="down"),
                 hypothesis, POSITIONS, DAY)
    unavailable = {"model": "unavailable", "event": "Условие проверяется.", "factor": "Проверяемый фактор.",
                   "effect": "Нужна проверяемая модель.", "limitations": "Не прогноз.",
                   "missing_link": "Не хватает обоснованного перехода к цене бумаги."}
    assert validate(unavailable, hypothesis, POSITIONS, DAY) is unavailable


@pytest.mark.parametrize("label,ticker", [
    ("SBER", "SBER"), ("Сбера", "SBER"), ("Газпрома", "GAZP"),
    ("Газпром нефти", "SIBN"), ("Газпромнефти", "SIBN"), ("Газпром–нефти", "SIBN"),
])
def test_fallback_executes_only_explicit_verified_ticker_or_issuer(label, ticker):
    holdings = POSITIONS | {"SIBN": Decimal(2), "GAZP": Decimal(3)}
    plan = explicit_equity_condition({"description": f"Пусть акции {label} упадут на 7%."}, holdings, DAY)
    assert plan["shocks"][0]["ticker"] == ticker
    assert plan["shocks"][0]["magnitude"] == 7


@pytest.mark.parametrize("label", ["Газпром нефти", "Газпромнефти", "Газпром-нефти", "Газпром–нефти"])
def test_gazprom_neft_is_not_a_gazprom_shock(label):
    quote = f"Пусть акции {label} упадут на 7%"
    with pytest.raises(PlanningGap):
        validate(proposal(quote, ticker="GAZP"), {"description": quote}, {"GAZP": 3}, DAY)
    assert explicit_equity_condition({"description": quote}, {"GAZP": 3}, DAY) is None


def test_semantic_refusal_falls_back_only_for_executable_user_condition(monkeypatch):
    unavailable = {"model": "unavailable", "event": "Условие проверяется.", "factor": "Проверяемый фактор.",
                   "effect": "Нужна модель.", "limitations": "Не прогноз.", "missing_link": "Модель."}
    blob = json.dumps({"choices": [{"message": {"content": json.dumps({"proposal": unavailable})}}]}).encode()
    monkeypatch.setattr("semantic_planner.urlopen", lambda *a, **k: BytesIO(blob))
    planner = SemanticPlanner("http://unused.test", "fixture")
    hypothesis = {"description": "Пусть акции Сбера упадут на 7%."}
    assert planner.propose(hypothesis, POSITIONS, DAY, 1)["model"] == "direct_price"
    assert planner.propose({**hypothesis, "source_ids": ["news:test"]}, POSITIONS, DAY, 1)["model"] == "unavailable"


@pytest.mark.parametrize("name,ticker,wrong_class", [
    ("Сбера", "SBER", "привилегированные"), ("Сургутнефтегаза", "SNGS", "привилегированные"),
    ("Татнефти", "TATN", "привилегированные"), ("Транснефти", "TRNFP", "обыкновенные"),
])
def test_truncated_quote_cannot_hide_share_class(name, ticker, wrong_class):
    quote = f"акции {name} упадут на 7%"
    holdings = {ticker: Decimal(2)}
    with pytest.raises(PlanningGap, match="класс акций"):
        validate(proposal(quote, ticker=ticker), {"description": f"Пусть {wrong_class} {quote}."}, holdings, DAY)


def test_explicit_compatible_share_class_can_be_repriced():
    for ticker, name, share_class in (("SBER", "Сбера", "обыкновенные"), ("TRNFP", "Транснефти", "привилегированные")):
        quote = f"Пусть {share_class} акции {name} упадут на 7%"
        plan = proposal(quote, ticker=ticker)
        assert validate(plan, {"description": quote}, {ticker: Decimal(2)}, DAY) is plan


def test_no_percent_borrowed_from_other_ticker_in_same_quote():
    quote = "Акции SBER упадут на 3%, а акции YDEX упадут на 7%"
    with pytest.raises(InvalidProposal):
        validate(proposal(quote, ticker="SBER", magnitude=7), {"description": quote}, POSITIONS, DAY)


def test_no_invented_link_to_price_from_lending_rate():
    quote = "ставка по потребкредитам Сбера снизится на 4%, есть ли эффект на акции?"
    hypothesis = {"description": quote}
    with pytest.raises(PlanningGap):
        validate(proposal(quote, ticker="SBER", magnitude=4), hypothesis, POSITIONS, DAY)
    refuse = proposal(quote)
    refuse.pop("shocks")
    refuse.update(model="unavailable", missing_link="Нет модели от ставки к цене.")
    assert validate(refuse, hypothesis, POSITIONS, DAY) is refuse
    with pytest.raises(InvalidProposal):
        validate({**refuse, "shocks": []}, hypothesis, POSITIONS, DAY)


@pytest.mark.parametrize("text", [
    "Как выпуск акций SBER объёмом 10% повлияет на их цену?",
    "Что будет, если выпуск акций SBER снизит долю акционеров на 10%?",
    "Вчера акции SBER упали на 10%",
    "При закрытии торгов акции SBER упали на 10%",
    "Если вас интересует вчерашний день: акции SBER упали на 10%",
    "Допустим, деньги останутся в портфеле. Акции SBER упали на 10%",
    "У меня есть SBER. Если акции Яндекса упадут на 10%, что с портфелем?",
])
def test_plain_news_is_not_an_authorized_price_shock(text):
    with pytest.raises(PlanningGap, match="прямое условное движение"):
        validate(proposal(text, ticker="SBER", magnitude=10), {"description": text}, POSITIONS, DAY)


@pytest.mark.parametrize("text", [
    "Пусть акции SBER упадут на 10%, а остальные цены не меняются.",
    "Что станет с портфелем при падении котировок SBER на 10%?",
    "Я держу SBER. Если его акции упадут на 10%, что с портфелем?",
])
def test_direct_hypothetical_price_shocks_remain_available(text):
    quote = text.split("%,")[0] + "%" if "%," in text else text
    plan = proposal(quote, ticker="SBER", magnitude=10)
    assert validate(plan, {"description": text}, POSITIONS, DAY) is plan


def test_lending_rate_is_separate_and_requires_exact_percentage_points():
    quote = "Сбер сообщил о снижении минимальных ставок по потребительским кредитам на один процентный пункт"
    row = proposal(quote, ticker="SBER", magnitude=1, basis="rate_pp")
    hyp = {"description": "Маржа по новым выдачам", "event_context": quote}
    assert validate(row, hyp, POSITIONS, DAY) is row
    for unsupported in (quote.replace("процентный пункт", "процент"), quote.replace("Сбер", "ЦБ"),
                        "ЦБ снизит ставку на один процентный пункт; Сбер выдаёт ипотеку"):
        changed = {**row, "shock": {**row["shock"], "evidence": unsupported}}
        with pytest.raises((InvalidProposal, PlanningGap)):
            validate(changed, {**hyp, "event_context": unsupported}, POSITIONS, DAY)
    portfolio = ("snap", "a" * 64, datetime(2026, 11, 28, tzinfo=UTC), POSITIONS, (), {})
    entry = issuer_interest.build_entry(portfolio, valuation_day(DAY), row["shock"], None)
    _prepare(entry, portfolio)
    assert entry["stress_drivers"][issuer_interest.DELTA]["default"] == -0.01
    assert entry["issuer_interest"]["reference_balance_rub"] == 1_000_000
    assert not entry["bindings"] and "portfolio_rub" not in entry["base"]["fields"]


@pytest.mark.parametrize("text,direction", [
    ("Сбер снизил ставку по кредитам до 15%, а ЦБ снизил ключевую ставку на 1 п.п.", "down"),
    ("Сбер не повысил ставку по кредитам на 1 п.п.", "up"),
    ("Сбер заявил о снижении ставки по кредитам до 15%, а другой банк снизил ставку на 1 п.п.", "down"),
])
def test_issuer_does_not_borrow_delta_or_use_negated_statement(text, direction):
    row = proposal(text, ticker="SBER", magnitude=1, basis="rate_pp", direction=direction)
    with pytest.raises(PlanningGap, match="нет однозначного изменения"):
        validate(row, {"description": text}, POSITIONS, DAY)


def test_reviewed_rate_module_with_explicit_empty_parameters_is_admissible():
    ref = registry_pb.ModuleRef(id=issuer_interest.ROLE, version=2, sha256=b"x" * 32)
    definition = {"parameters": {}, "outputs": {issuer_interest.OUTPUT: {"op": "multiply", "args": [
        {"op": "current", "name": name} for name in (issuer_interest.BALANCE, issuer_interest.DELTA)]}}}
    doc = {"id": ref.id, "version": ref.version, "schema_version": "1", "definition": definition}
    assert issuer_interest.compatible(doc, ref)
    definition["parameters"] = {"extra": {"value": 1, "unit": "1"}}
    assert not issuer_interest.compatible(doc, ref)


def test_replay_needs_source_date_and_explicit_replay_intent():
    quote = "Закрытие SBER на 2026-11-27: рост на 1,22%"
    row = proposal(quote, ticker="SBER", basis="replay", direction="up", magnitude=0, observed="2026-11-27")
    assert validate(row, {"title": "Повтор закрытий", "description": quote}, POSITIONS, DAY) is row
    with pytest.raises(InvalidProposal):
        validate(row, {"title": "Динамика торгов", "description": quote}, POSITIONS, DAY)
    with pytest.raises(InvalidProposal):
        _strict_json('{"model":1,"model":2}')


def test_qualitative_shock_rejects_placeholder_fields():
    quote = "Пусть акции SBER упадут"
    row = proposal(quote, ticker="SBER", basis="qualitative")
    hypothesis = {"description": quote}
    assert validate(row, hypothesis, POSITIONS, DAY) is row
    row["shocks"][0]["magnitude"] = 0
    with pytest.raises(InvalidProposal, match="unexpected shock fields"):
        validate(row, hypothesis, POSITIONS, DAY)


def test_planner_requires_tagged_envelope_and_preserves_decimal(monkeypatch):
    quote = "Пусть акции SBER упадут на 7,25%"
    plan = proposal(quote, ticker="SBER", magnitude=7.25)
    reply = {"proposal": plan}

    def fake_open(request, *, timeout):
        assert request.get_header("X-llm-agent") == "scenario-agent"
        payload = json.loads(request.data)
        schema = payload["response_format"]["json_schema"]["schema"]
        variants = schema["properties"]["proposal"]["anyOf"]
        assert [branch["properties"]["model"]["enum"][0] for branch in variants] == [
            "direct_price", "issuer_interest", "unavailable"]
        return BytesIO(json.dumps({"choices": [{"message": {"content": json.dumps(reply)}}]}).encode())

    monkeypatch.setattr("semantic_planner.urlopen", fake_open)
    planner = SemanticPlanner("http://unused/v1", "fixture")
    accepted = planner.propose({"description": quote}, POSITIONS, DAY, 1)
    assert accepted["shocks"][0]["magnitude"] == Decimal("7.25")
    assert type(accepted["shocks"][0]["magnitude"]) is Decimal
    reply = plan
    with pytest.raises(InvalidProposal, match="envelope"):
        planner.propose({"description": quote}, POSITIONS, DAY, 1)


class Aborted(Exception):
    pass


class MarketError(grpc.RpcError):
    def code(self):
        return grpc.StatusCode.FAILED_PRECONDITION


@pytest.fixture
def revision(monkeypatch):
    replies, calls = [], []

    def fake_open(request, *, timeout):
        payload = json.loads(request.data)
        calls.append((json.loads(payload["messages"][1]["content"]), timeout))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return BytesIO(json.dumps({"choices": [{"message": {"content": json.dumps({"proposal": reply})}}]}).encode())

    monkeypatch.setattr("semantic_planner.urlopen", fake_open)
    market = Mock()
    market.CheckCoverage.return_value = market_pb.CoverageResult(snapshot_sha256=b"x" * 32)
    planner = SemanticPlanner("http://unused/v1", "fixture")
    agent = ScenarioAgent(None, None, None, "G" * 32, None, market=market, probe_token="M" * 32,
                          planner=planner, registry=Mock(), registry_token="R" * 32)
    agent._approved = Mock(return_value=None)
    context = Mock()
    context.time_remaining.return_value = 120
    context.abort.side_effect = lambda *args: (_ for _ in ()).throw(Aborted(*args))
    portfolio = ("snap", "a" * 64, datetime.combine(DAY, datetime.min.time(), UTC), POSITIONS, (), {})
    return agent, context, portfolio, replies, calls


@pytest.mark.parametrize("parameters, expected", [("", "базовый танкерный объём"),
                                                  (PARAMETER_EXAMPLE, "invalid tanker module evidence")])
def test_open_hormuz_gets_a_precise_non_portfolio_block_before_llm(revision, parameters, expected):
    agent, context, portfolio, _, calls = revision
    assert dict(STRESS_CASES)[6] == HORMUZ_INSURANCE
    text = "\n".join(filter(None, (HORMUZ_INSURANCE, parameters)))
    with pytest.raises(Aborted, match=expected):
        agent._semantic_entry({"description": text, "kind": "custom"}, portfolio, "run", context)
    assert calls == []
    agent._approved.assert_not_called()
    assert agent.registry.Resolve.call_count == bool(parameters)
    agent.market.CheckCoverage.assert_not_called()


def test_invalid_price_plan_is_revised_to_supported_issuer_sensitivity(revision):
    agent, context, portfolio, replies, calls = revision
    quote = "Сбер снизил ставку по ипотеке на один процентный пункт"
    hypothesis = {"title": "Ипотека Сбера", "description": quote, "source_ids": ["news-1"]}
    replies.extend([proposal(quote, ticker="SBER", magnitude=1),
                    proposal(quote, ticker="SBER", magnitude=1, basis="rate_pp")])

    entry = agent._semantic_entry(hypothesis, portfolio, "run", context)

    assert entry["issuer_interest"]["quoted_rate_delta_pp"] == -1
    assert entry["expected_snapshot_sha256"] == b"x" * 32
    _prepare(entry, portfolio)
    first, first_timeout = calls[0]
    second, second_timeout = calls[1]
    assert first["hypothesis"] == hypothesis and len(calls) == 2
    assert first == {key: value for key, value in second.items() if key != "validation_feedback"}
    assert second["validation_feedback"]["stage"] == "proposal_validation"
    assert "изменение цены конкретной бумаги" in second["validation_feedback"]["reason"]
    assert (first_timeout, second_timeout) == (85, 30)
    agent._approved.assert_called_once_with(issuer_interest.ROLE, "run", context)
    agent.market.CheckCoverage.assert_called_once()


@pytest.mark.parametrize("blocker", ["registry", "market"])
def test_revision_receives_actual_preflight_gap_and_rechecks_narrower_plan(revision, blocker):
    agent, context, portfolio, replies, calls = revision
    price = "Пусть акции SBER упадут на 7%"
    rate = "Сбер снизил ставку по ипотеке на один процентный пункт"
    hypothesis = {"description": f"{price}. {rate}."}
    replies.extend([proposal(price, ticker="SBER"), proposal(rate, ticker="SBER", magnitude=1, basis="rate_pp")])
    expected = "В Registry нет допущенного модуля агрегации"
    if blocker == "market":
        ref = registry_pb.ModuleRef(id="portfolio", version=PORTFOLIO_VERSION, sha256=PORTFOLIO_SHA)
        agent._approved.side_effect = [ref, None, None]

        def coverage(query, **kwargs):
            if query.baselines:
                raise MarketError()
            return agent.market.CheckCoverage.return_value

        agent.market.CheckCoverage.side_effect = coverage
        expected = "moex.close.SBER, moex.close.YDEX"

    entry = agent._semantic_entry(hypothesis, portfolio, "run", context)

    feedback = calls[1][0]["validation_feedback"]
    assert feedback["stage"] == "preflight" and expected in feedback["reason"]
    assert entry["issuer_interest"]["quoted_rate_delta_pp"] == -1
    assert not agent.market.CheckCoverage.call_args.args[0].baselines
    assert agent.market.CheckCoverage.call_count == (4 if blocker == "market" else 1)


def test_missing_unshocked_mark_only_excludes_that_position(revision):
    agent, context, portfolio, replies, calls = revision
    price = 'Пусть акции SBER упадут на 7%'
    replies.append(proposal(price, ticker='SBER'))
    ref = registry_pb.ModuleRef(id='portfolio', version=PORTFOLIO_VERSION, sha256=PORTFOLIO_SHA)
    agent._approved.side_effect = [ref, None]

    def coverage(query, **kwargs):
        if 'YDEX' in query.baselines:
            raise MarketError()
        assert set(query.baselines) == {'SBER'}
        return market_pb.CoverageResult(snapshot_sha256=b'x' * 32, baselines={
            'SBER': market_pb.Baseline(day=query.observation_as_of, value=100, dataset='moex.close.SBER'),
        })

    agent.market.CheckCoverage.side_effect = coverage
    entry = agent._semantic_entry({'description': price}, portfolio, 'run', context)
    assert entry['unpriced_equities'] == ['YDEX']
    assert entry['base']['drivers']['quantity_YDEX'] == {'default': 0}
    assert entry['base']['drivers']['quantity_SBER']['default'] == portfolio[3]['SBER']
    assert entry['expected_snapshot_sha256'] == b'x' * 32
    _prepare(entry, portfolio)
    assert len(calls) == 1
    assert agent.market.CheckCoverage.call_count == 4


def test_revision_cannot_borrow_credit_delta_from_feedback(revision):
    agent, context, portfolio, replies, calls = revision
    text = "Сбер снизил ставку по ипотеке"
    invented = text + " на один процентный пункт"
    replies.extend([proposal(text, ticker="SBER", magnitude=1),
                    proposal(invented, ticker="SBER", magnitude=1, basis="rate_pp")])
    with pytest.raises(Aborted) as error:
        agent._semantic_entry({"description": text}, portfolio, "run", context)
    assert error.value.args == (grpc.StatusCode.UNAVAILABLE, "invalid semantic proposal")
    assert len(calls) == 2
    agent._approved.assert_not_called()
    agent.market.CheckCoverage.assert_not_called()


def test_price_without_anchor_returns_actionable_planning_gap(revision):
    agent, context, portfolio, replies, calls = revision
    text = "Сбер снизил ставку по ипотеке на один процентный пункт"
    replies.extend([proposal(text, ticker="SBER", magnitude=1)] * 2)

    with pytest.raises(Aborted) as error:
        agent._semantic_entry({"description": text}, portfolio, "run", context)

    status, detail = error.value.args
    assert status == grpc.StatusCode.FAILED_PRECONDITION
    assert detail.startswith("planning_gap:") and "Укажите тикер" in detail
    assert len(calls) == 2
    agent._approved.assert_not_called()
    agent.market.CheckCoverage.assert_not_called()


def test_repeated_preflight_gap_stops_after_two_plans(revision):
    agent, context, portfolio, replies, calls = revision
    price = "Пусть акции SBER упадут на 7%"
    replies.extend([proposal(price, ticker="SBER")] * 2)
    with pytest.raises(Aborted) as error:
        agent._semantic_entry({"description": price}, portfolio, "run", context)
    assert error.value.args[0] == grpc.StatusCode.FAILED_PRECONDITION
    assert error.value.args[1].startswith("planning_gap:В Registry")
    assert len(calls) == 2
    agent.market.CheckCoverage.assert_not_called()


@pytest.mark.parametrize("technical", [False, True])
def test_terminal_refusal_and_transport_failure_do_not_trigger_revision(revision, technical):
    agent, context, portfolio, replies, calls = revision
    unavailable = {"model": "unavailable", "event": "Ставка изменилась.", "factor": "Кредиты.",
                   "effect": "Не оценён.", "limitations": "Нет данных.", "missing_link": "Нет дельты ставки."}
    replies.append(URLError("offline") if technical else unavailable)
    with pytest.raises(Aborted) as error:
        agent._semantic_entry({"description": "Сбер снизил ставку"}, portfolio, "run", context)
    assert error.value.args[0] == (grpc.StatusCode.UNAVAILABLE if technical else grpc.StatusCode.FAILED_PRECONDITION)
    assert len(calls) == 1
    agent._approved.assert_not_called()
    agent.market.CheckCoverage.assert_not_called()


def test_without_manifest_builds_one_step_comparison_and_analytic_sensitivity():
    portfolio = ("snap", "a" * 64, datetime(2026, 11, 28, tzinfo=UTC), POSITIONS, ("BOND",), {"BOND": Decimal(2)})
    ref = registry_pb.ModuleRef(id="portfolio", version=PORTFOLIO_VERSION, sha256=PORTFOLIO_SHA)
    guide = valuation_day(DAY)
    entry = build_entry(portfolio, guide, {"SBER": Decimal("0.9")}, ref, None)
    start, end, aliases, mods, base, stress, marks, missing, _ = _prepare(entry, portfolio)
    assert start == end == date(2026, 11, 30) and not aliases
    assert list(mods) == [ref]
    assert set(marks) == set(POSITIONS)
    assert marks["SBER"]["drivers"] == ["starting_asset_price_SBER"]
    assert missing["equity_price_level"]["outputs"] == ["asset_price_SBER"]
    assert base["drivers"]["equity_price_ratio_SBER"]["default"] == 1
    assert stress["equity_price_ratio_SBER"]["default"] == .9
    assert "BOND" not in str(base["drivers"])
    result = sensitivity([{"basis": "qualitative", "ticker": "SBER", "direction": "down"}], {},
                         {"SBER": SimpleNamespace(value=200)}, POSITIONS)
    assert "-250.00 ₽" in result and "-750.00 ₽" in result


def test_fixed_equity_plans_pin_inputs_and_never_request_generation():
    owner = ('demo-diversified-a7c0c2058a36372fed2d9366',
             '3043411880e1d560b112f9ee9846ba3832c5eeb221be8df36292071c8446cf43',
             datetime(2026, 11, 28, tzinfo=UTC), {'SBER': 20, 'YDEX': 3, 'T': 6, 'NLMK': 7}, (), {})
    plans = ScenarioAgent._prepared_equities(owner)
    assert len(plans) == 3
    for plan in plans.values():
        start, end, _, modules, base, shocks, marks, missing, _ = _prepare(plan, owner)
        assert start == date(2026, 11, 30) and end == date(2026, 12, 4) and set(marks) == set(owner[3])
        assert len(base['timeline']['sessions']) == 5
        assert plan['observation_as_of'] == '2026-11-27' and not missing
        assert {(ref.id, ref.version) for ref in modules} == {('portfolio', 5), ('equity_price_level', 1)}
        assert all(base['drivers'][driver]['default'] == 1 for driver in shocks)
    assert plans['demo-diversified-t-nlmk-down']['stress_drivers'] == {
        'equity_price_ratio_T': {'default': .95}, 'equity_price_ratio_NLMK': {'default': .90}}
    assert not ScenarioAgent._prepared_equities((owner[0], 'b' * 64, *owner[2:]))


def test_reviewed_base_price_contract_leaves_extra_ratios_neutral():
    from price_level import BASE_PRICE_SHA, BASE_PRICE_SLOTS

    price = registry_pb.ModuleRef(id="equity_price_level", version=1, sha256=BASE_PRICE_SHA)
    outputs = {f"asset_price_{ticker}": {"op": "multiply", "args": [
        {"op": "current", "name": f"starting_asset_price_{ticker}"},
        {"op": "current", "name": f"equity_price_ratio_{ticker}"}]} for ticker in BASE_PRICE_SLOTS}
    doc = {"schema_version": "1", "id": price.id, "version": price.version, "definition": {"outputs": outputs}}
    assert compatible_price_module(doc, price, ["SBER"])
    assert not compatible_price_module(doc, price, ["SBER", "MTSS"])
    other = registry_pb.ModuleRef(id=price.id, version=price.version, sha256=b"x" * 32)
    assert not compatible_price_module(doc, other, ["SBER"])
    portfolio = ("snap", "a" * 64, datetime(2026, 11, 28, tzinfo=UTC), POSITIONS, (), {})
    valuation = registry_pb.ModuleRef(id="portfolio", version=PORTFOLIO_VERSION, sha256=PORTFOLIO_SHA)
    entry = build_entry(portfolio, valuation_day(DAY), {"SBER": Decimal("0.93")}, valuation, price)
    _, _, _, mods, base, stress, _, missing, _ = _prepare(entry, portfolio)
    assert len(mods) == 2 and not missing
    assert base["drivers"]["equity_price_ratio_SBER"]["default"] == 1
    assert stress["equity_price_ratio_SBER"]["default"] == .93
    for ticker in BASE_PRICE_SLOTS - {"SBER"}:
        assert f"equity_price_ratio_{ticker}" not in stress
        assert base["drivers"][f"equity_price_ratio_{ticker}"]["default"] == 1
        assert f"asset_price_{ticker}" not in base["drivers"]


def test_reusable_price_module_must_match_document_scope_and_expression():
    ref = registry_pb.ModuleRef(id="equity_price_level", version=42, sha256=b"x" * 32)
    expression = {"op": "multiply", "args": [{"op": "current", "name": "starting_asset_price_YDEX"},
                                              {"op": "current", "name": "equity_price_ratio_YDEX"}]}
    doc = {"schema_version": "1", "id": ref.id, "version": ref.version,
           "definition": {"outputs": {"asset_price_YDEX": expression}}}
    assert compatible_price_module(doc, ref, ["YDEX"])
    assert not compatible_price_module(doc, ref, ["SBER"])
    expression["args"][1]["name"] = "equity_price_ratio_SBER"
    assert not compatible_price_module(doc, ref, ["YDEX"])
