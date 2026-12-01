import json
from datetime import date
from pathlib import Path

import pytest

from historical.compare import DATA, compare


CASES = json.loads((DATA / "scenarios.json").read_bytes())
OBSERVED = json.loads((DATA / "observations.json").read_bytes())


def test_catalog_is_complete_and_module_references_exist():
    catalog = Path(__file__).resolve().parents[2] / "module-registry/modules/base/catalog.json"
    module_ids = {row["id"] for row in json.loads(catalog.read_bytes())["modules"]}
    assert [row["document_number"] for row in CASES] == list(range(2, 11))
    assert len(OBSERVED) == len(CASES) and set(OBSERVED) == {row["id"] for row in CASES}
    for row in CASES:
        assert date.fromisoformat(row["as_of"]) < date.fromisoformat(row["event_date"])
        assert set(row["existing_modules"]) <= module_ids


@pytest.mark.parametrize("case", CASES, ids=[row["id"] for row in CASES])
def test_published_window_and_return(case):
    observed = OBSERVED[case["id"]]
    points = observed["prices"]
    dates = [date.fromisoformat(day) for day, _ in points]
    assert dates == sorted(set(dates))
    start = observed.get("undated_start", {}).get("price", points[0][1])
    assert (points[-1][1] / start - 1) * 100 == pytest.approx(observed["reported_return_pct"], abs=0.1)
    forecast = {**case, "prices": dict.fromkeys((day for day, _ in points), start)}
    if case["document_number"] in (3, 5, 9):
        assert observed["window"] == "approximate"
        with pytest.raises(ValueError, match="approximate"):
            compare(case, observed, forecast)
    else:
        assert observed["window"] == "dated" and points[0][0] == case["as_of"]
        rows = compare(case, observed, forecast)["checkpoints"]
        assert len(rows) == len(points)
        assert all(row["forecast_return_pct"] == 0 for row in rows)
        assert rows[-1]["error_percentage_points"] == pytest.approx(-observed["reported_return_pct"], abs=0.1)


def test_wheat_reversal_and_benchmark_alignment():
    case = next(row for row in CASES if row["document_number"] == 4)
    observed = OBSERVED[case["id"]]
    prices = {"2023-07-14": 6.615, "2023-07-21": 6.615, "2023-08-17": 6.615}
    forecast = {**case, "prices": prices}
    rows = compare(case, observed, forecast)["checkpoints"]
    assert rows[1]["observed_return_pct"] > 0 > rows[2]["observed_return_pct"]
    with pytest.raises(ValueError, match="instrument"):
        compare(case, observed, {**forecast, "instrument": "US HRW"})
    del prices["2023-07-21"]
    with pytest.raises(ValueError, match="2023-07-21"):
        compare(case, observed, forecast)
