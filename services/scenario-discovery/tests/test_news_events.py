from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

from scenario_discovery.scenarios.discovery import affected_tickers
from scenario_discovery.scenarios.news_events import group_events
from scenario_discovery.scenarios.news_queries import news_queries
from scenario_discovery.scenarios.retrieval import ranked_news


def test_industry_issuer_and_factor_queries_are_distinct_and_bounded():
    factors = [{"id": "oil", "name": "Нефть", "tickers": ["LKOH", "TATN"], "weight": .8}]
    position = {"kind": "share", "factor_ids": ["oil"], "weight": .4, "aliases": ["RU0009024277"]}
    context = {"factors": factors, "news_instruments": [
        {**position, "ticker": "LKOH"}, {**position, "ticker": "TATN", "aliases": []},
        *[{**position, "ticker": f"Test{i}", "aliases": [], "weight": .001} for i in range(20)],
    ]}
    factor, industry, issuer, *_ = queries = news_queries(context)
    assert len(queries) == 16
    assert "Brent" in factor.terms and not factor.scope
    assert "экспорт нефти" in industry.terms and industry.scope == ("LKOH", "TATN")
    assert {"Лукойл", "LKOH", "RU0009024277"} == set(issuer.terms)
    assert issuer.scope == ("LKOH",)


def article(id_, title, source):
    return {"article_id": id_, "title": title, "text": title, "source_name": source,
            "published_at": "2026-01-09T12:00:00+00:00"}


def test_top_slots_are_events_not_headline_copies():
    articles = [article("main", "ОПЕК официально продлит ограничения добычи нефти на 2 месяца", "Agency 1"),
                article("copy", "ОПЕК официально продлит ограничения добычи нефти на 2 месяца!", "Agency 2"),
                article("change", "ОПЕК официально продлит ограничения добычи нефти на 3 месяца", "Agency 1"),
                article("denial", "ОПЕК официально не продлит ограничения добычи нефти на 2 месяца", "Agency 2")]
    events = group_events(articles)
    assert [a["article_id"] for a in events] == ["main", "change", "denial"]
    assert events[0]["related_sources"] == articles[1:2]
    assert [a["article_id"] for a in group_events(articles, excluded=["copy"])] == ["change", "denial"]


def test_weight_cannot_rescue_irrelevant_candidate_and_issuer_scope_is_preserved():
    factors = [{"id": "oil", "name": "Нефть", "tickers": ["LKOH", "TATN"], "weight": .9}]
    context = {"factors": factors, "news_instruments": [
        {"ticker": "LKOH", "kind": "share", "factor_ids": ["oil"], "weight": .3, "aliases": []},
    ]}
    irrelevant = SimpleNamespace(**article("bad", "Спорт", "B"))
    good = SimpleNamespace(**article("issuer", "Лукойл меняет дивидендную политику", "A"))
    response = SimpleNamespace(batches=[SimpleNamespace(publications=[irrelevant]),
                                        SimpleNamespace(publications=[]), SimpleNamespace(publications=[good])])
    with (patch("scenario_discovery.scenarios.retrieval._news_call", return_value=response),
          patch("scenario_discovery.scenarios.retrieval.post_json", side_effect=[{"scores": [-2]}, {"scores": [2]}])):
        hit, = ranked_news(context, datetime(2026, 1, 10, tzinfo=UTC))
    assert hit["article_id"] == "issuer"
    assert affected_tickers(factors, {"source_ids": ["issuer"], "factor_ids": ["oil"]}, {"issuer": hit}) == ["LKOH"]
