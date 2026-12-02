import pytest
from independent_cost_check import parse_pages


def pages(url):
    sber = "/SBER/" in url
    assert "from=2026-07-01" in url and "till=2026-11-30" in url
    data = [["2026-07-04 00:00:00", 301 if sber else 107, 100]]
    if sber:
        data += [["2026-07-05 00:00:00", 299, 100], ["2026-07-06 00:00:00", 299, 0]]
    return {
        "candles": {
            "columns": ["begin", "close", "volume"],
            "data": data if url.endswith("start=0") else [],
        }
    }


def test_parse_intersection_keeps_weekends_and_no_fill():
    marks, sizes, gaps = parse_pages(pages)
    assert [(m.day, m.oil, m.fund, m.known_date) for m in marks] == [
        ("2026-07-04", 301, 107, "2026-07-04")
    ]
    assert sizes == {"SBER": [3, 0], "GAZP": [1, 0]}
    assert gaps == {"only_sber": ["2026-07-05"], "only_gazp": []}


def test_candles_outside_sample_are_not_silently_used():
    def wrong_date(url):
        page = pages(url)
        page["candles"]["data"][0][0] = "2026-06-30 00:00:00"
        return page

    with pytest.raises(ValueError, match="Unexpected or duplicate ISS candle date"):
        parse_pages(wrong_date)
