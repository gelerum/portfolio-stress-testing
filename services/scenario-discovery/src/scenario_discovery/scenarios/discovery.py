"""Select relevant news and build scenario proposals for a portfolio."""

import logging
from datetime import UTC, datetime
from time import monotonic

from ..input_files.portfolio import process_portfolio
from ..input_files.validation import timestamp
from .close_move import close_move_scenario
from .factors import FACTORS, context_for, topics
from .llm import generate_with_llm
from .news_events import group_events
from .retrieval import ranked_news

LOG = logging.getLogger(__name__)


def _generate_news_scenarios(context, selected):
    if not selected:
        return []
    started = monotonic()
    try:
        scenarios = generate_with_llm(context, selected)
    except Exception as exc:
        LOG.info("Discovery generation: candidates=%d result=%s duration=%.2fs",
                 len(selected), type(exc).__name__, monotonic() - started)
        raise
    LOG.info("Discovery generation: candidates=%d cards=%d duration=%.2fs",
             len(selected), len(scenarios), monotonic() - started)
    return scenarios


def user_scenario(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
        raise ValueError("Собственный сценарий должен содержать текст длиной до 4000 символов")
    return text


def discover(data, profile_reader=None, close_move_reader=None):
    if not isinstance(data, dict):
        raise ValueError("Запрос должен быть объектом")  # noqa: TRY004 - request validation error
    custom = data.get("custom_text", "")
    if custom != "":
        text = user_scenario(custom)
        return {"mode": "user", "scenarios": [{"origin": "user", "generation_mode": "user",
                "title": text, "description": text, "factor_ids": [], "source_ids": [],
                "affected_tickers": [], "assumptions": []}]}
    mode = data.get("mode", "demo" if "news_pack" in data else "llm")
    if mode not in ("demo", "llm"):
        raise ValueError("Неизвестный режим")
    snapshot = process_portfolio(data.get("portfolio"))
    profiles = profile_reader(snapshot["positions"], snapshot["as_of"]) if profile_reader else None
    context = context_for(snapshot, profiles)
    pack = data.get("news_pack", {"articles": [], "rejected": []})
    close_move = None
    if mode == "llm" and "news_pack" not in data:
        as_of = timestamp(data["as_of"]) if data.get("as_of") else datetime.now(UTC)
        if close_move_reader and data["portfolio"].get("synthetic_holdings") is True:
            ranked = ranked_news(context, as_of, limit=144, equity_close_search=True)
            close_move = close_move_scenario({**snapshot, "synthetic_holdings": True}, ranked, close_move_reader)
            selected = group_events(ranked, excluded=close_move["source_ids"] if close_move else ())[:8]
        else:
            selected = ranked_news(context, as_of)
    elif mode == "llm" and data.get("local_vector_search"):
        from .local_search import local_ranked_news
        selected = local_ranked_news(context, pack["articles"])
    else:
        selected = select_from_file(context, pack)
    if mode == "llm":
        scenarios = _generate_news_scenarios(context, selected)
        if close_move:
            scenarios = [close_move, *scenarios[:1]]
    else:
        scenarios, used_factors = [], set()
        for article in selected:
            factor_id = next((f for f in article["factor_ids"] if f not in used_factors), None)
            if factor_id is None:
                continue
            used_factors.add(factor_id)
            scenarios.append({"title": FACTORS[factor_id]["event"],
                              "description": "Основание для исследования: «" + article["title"] + "».",
                              "factor_ids": [factor_id], "source_ids": [article["article_id"]],
                              "assumptions": ["Условие и срок заданы учебным шаблоном."]})
            if len(scenarios) == 2:
                break
    proposals = []
    evidence = {row["article_id"]: row for a in selected for row in [a, *a.get("related_sources", [])]}
    for index, scenario in enumerate(scenarios, 1):
        affected = affected_tickers(context["factors"], scenario, evidence)
        title = scenario["title"]
        scenario = {**scenario, "title": title[:1].upper() + title[1:]}
        fields = ("title", "description", "factor_ids", "source_ids", "assumptions")
        proposals.append({**{key: scenario[key] for key in fields},
                          **{key: scenario[key] for key in ("event_context", "outcomes") if key in scenario},
                          "scenario_id": f"prototype-{index}",
                          "portfolio_snapshot_id": snapshot["portfolio_snapshot_id"],
                          "origin": "news", "generation_mode": mode,
                          "affected_tickers": affected, "status": "requires_simulation_planning"})
    articles = [{key: value for key, value in article.items() if key != "source_url"}
                for article in selected]
    return {"mode": mode, "portfolio": snapshot, "context": {k: v for k, v in context.items() if k != "news_instruments"}, "articles": articles,
            "scenarios": proposals, "rejected_news": pack["rejected"],
            "notice": "Discovery подбирает гипотезы для дальнейшего расчёта. " + context["mapping_notice"]}


def affected_tickers(factors, scenario, evidence):
    affected = set()
    for factor in factors:
        factor_id = factor["id"]
        if factor_id not in scenario["factor_ids"]:
            continue
        matches = [evidence[src] for src in scenario["source_ids"]
                   if src in evidence and factor_id in evidence[src]["factor_ids"]]
        scopes = [row.get("ticker_scope", {}).get(factor_id) for row in matches]
        if not scopes or any(scope is None for scope in scopes):
            affected.update(factor["tickers"])
        else:
            scoped = {ticker for scope in scopes for ticker in scope}
            affected.update(ticker for ticker in factor["tickers"] if ticker.upper() in scoped)
    return sorted(affected)


def select_from_file(context, pack):
    ranked = []
    for article in pack["articles"]:
        # The headline establishes the topic. For generic headlines use the lead.
        subject = topics(article["title"]) or topics(article["text"][:400])
        matched = [f for f in context["factors"] if f["id"] in subject]
        if matched:
            ranked.append({**article, "factor_ids": [f["id"] for f in matched],
                           "relevance": max(f["weight"] for f in matched)})
    ranked.sort(key=lambda a: (a["relevance"], timestamp(a["published_at"])), reverse=True)
    return ranked[:8]
