"""Select relevant news and build scenario proposals for a portfolio."""

from datetime import UTC, datetime

from ..input_files.portfolio import process_portfolio
from ..input_files.validation import timestamp
from .factors import FACTORS, context_for, topics
from .retrieval import ranked_news
from .llm import QUESTION, generate_with_llm


def user_scenario(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
        raise ValueError("Собственный сценарий должен содержать текст длиной до 4000 символов")
    return text


def discover(data):
    if not isinstance(data, dict):
        raise ValueError("Запрос должен быть объектом")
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
    context = context_for(snapshot)
    pack = data.get("news_pack", {"articles": [], "rejected": []})
    if mode == "llm" and "news_pack" not in data:
        as_of = timestamp(data["as_of"]) if data.get("as_of") else datetime.now(UTC)
        selected = ranked_news(context, as_of)
    elif mode == "llm" and data.get("local_vector_search"):
        from .local_search import local_ranked_news
        selected = local_ranked_news(context, pack["articles"])
    else:
        selected = select_from_file(context, pack)
    if mode == "llm":
        scenarios = generate_with_llm(context, selected) if selected else []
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
    for index, scenario in enumerate(scenarios, 1):
        affected = sorted({ticker for f in context["factors"] if f["id"] in scenario["factor_ids"] for ticker in f["tickers"]})
        condition = scenario["title"].removeprefix(QUESTION).rstrip("?")
        scenario = {**scenario, "title": condition[:1].upper() + condition[1:]}
        fields = ("title", "description", "factor_ids", "source_ids", "assumptions")
        proposals.append({**{key: scenario[key] for key in fields}, "scenario_id": f"prototype-{index}",
                          "portfolio_snapshot_id": snapshot["portfolio_snapshot_id"],
                          "origin": "news", "generation_mode": mode,
                          "affected_tickers": affected, "status": "requires_simulation_planning"})
    articles = [{key: value for key, value in article.items() if key != "source_url"}
                for article in selected]
    return {"mode": mode, "portfolio": snapshot, "context": context, "articles": articles,
            "scenarios": proposals, "rejected_news": pack["rejected"],
            "notice": "Прототип подбирает гипотезы для дальнейшего расчёта. Связи компаний с факторами взяты из учебного справочника."}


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
