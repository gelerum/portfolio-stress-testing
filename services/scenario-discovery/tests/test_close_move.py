from unittest.mock import Mock

from scenario_discovery.scenarios.close_move import close_move_scenario
from scenario_discovery.scenarios.discovery import discover


def test_observed_news_move_must_match_point_in_time_closes():
    snapshot = {"synthetic_holdings": True, "as_of": "2026-11-28T15:00:00Z", "positions": [{"ticker": "SBER"}]}
    article = {"published_at": "2026-11-30T09:00:00Z", "text":
               "Акции Сбербанка в пятницу выросли на 1,22% и закрылись на 288,6 ₽.",
               "factor_ids": ["bank_rates"], "article_id": "record-1"}
    verify = Mock(return_value=Mock(close=288.6, previous_close=285.11))
    card = close_move_scenario(snapshot, [article], verify)
    assert card["source_ids"] == ["record-1"]
    assert "2026-11-27: +1.22%" in card["description"]
    assert card["title"] == "Повтор движения SBER 2026-11-27"
    assert not close_move_scenario(snapshot, [], verify)
    assert not close_move_scenario(snapshot, [article | {"text": article["text"].replace("1,22%", "1,23%")}], verify)
    assert not close_move_scenario(snapshot, [article | {"published_at": "2026-12-07T09:00:00Z"}], verify)
    assert not close_move_scenario(snapshot | {"synthetic_holdings": False}, [article], verify)


def test_discovery_uses_ranked_article_not_a_prepared_card(monkeypatch):
    portfolio = {"synthetic_holdings": True, "portfolio_snapshot_id": "example", "as_of": "2026-11-28T15:00:00Z",
                 "valuation_currency": "RUB", "total_positions_value": "100", "positions": [{"ticker": "SBER",
                     "instrument_uid": "demo-sber", "instrument_type": "share", "name": "Сбербанк",
                     "quantity_unit": "security", "quantity": "1", "position_value_in_valuation_currency": "100"}]}
    ranked = Mock(return_value=[{"published_at": "2026-11-30T09:00:00Z", "text":
                                "Акции Сбербанка в пятницу выросли на 1,22% и закрылись на 288,6 ₽.",
                                "factor_ids": ["bank_rates"], "article_id": "record-1"}])
    monkeypatch.setattr("scenario_discovery.scenarios.discovery.ranked_news", ranked)
    check = Mock(return_value=Mock(close=288.6, previous_close=285.11))
    result = discover({"portfolio": portfolio}, close_move_reader=check)
    card, = result["scenarios"]
    assert card["source_ids"] == ["record-1"]
    ranked.return_value = []
    assert not discover({"portfolio": portfolio}, close_move_reader=check)["scenarios"]
