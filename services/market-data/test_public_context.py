import io
import json
from datetime import date
from unittest.mock import patch
from zipfile import ZipFile

import pytest

from public_context import _alfred, _eia_series, _eurostat, _rows, load_public_context


def test_alfred_matches_vintage_and_does_not_fill_missing_days():
    start, vintage = date(2022, 1, 1), date(2022, 1, 4)
    csv = "observation_date,VIXCLS_20220104\n2022-01-03,16.60\n2022-01-04,.\n"
    points = _alfred(csv, "VIXCLS", vintage)
    assert _rows(points, start, vintage, vintage) == [["2022-01-03", 16.6, "2022-01-04", None]]
    with pytest.raises(ValueError, match="не подтвердил"):
        _alfred(csv, "VIXCLS", start)


def test_selective_fred_load_does_not_touch_eia_or_other_series():
    start, vintage = date(2022, 1, 1), date(2022, 1, 4)
    csv = b"observation_date,DEXJPUS_20220104\n2022-01-03,115.30\n"
    with (patch("public_context._download_eia") as eia,
          patch("public_context._download", return_value=csv) as download):
        loaded = load_public_context(start, vintage, series_ids=("alfred.usd_jpy",))
    assert list(loaded) == ["alfred.usd_jpy"]
    spec, rows = loaded["alfred.usd_jpy"]
    assert spec["unit"] == "JPY/USD"
    assert rows == [["2022-01-03", 115.3, "2022-01-04", None]]
    assert "vintage_date=2022-01-04" in download.call_args.args[0]
    download.assert_called_once()
    eia.assert_not_called()


def test_eurostat_preserves_true_zero_and_checks_exact_partner():
    payload = {
        "source": "ESTAT", "updated": "2025-06-02T00:00:00+02:00",
        "id": ["time", "partner"], "size": [2, 1], "value": {"1": 0},
        "dimension": {
            "time": {"category": {"index": {"2025-03": 0, "2025-04": 1}}},
            "partner": {"category": {"index": {"RU": 0}}},
        },
    }
    published, points = _eurostat(payload, {"partner": "RU"})
    assert published == date(2025, 6, 1)
    assert points == [(date(2025, 4, 1), 0.0)]
    with pytest.raises(ValueError, match="не подтвердил"):
        _eurostat(payload, {"partner": "TOTAL"})


def test_eia_units_and_date_availability():
    key = "INTL.57-1-RUS-TBPD.M"
    wanted = {key: {"source_unit": "thousand barrels per day", "scale": 0.001}}
    payload = {"series_id": key, "units": "thousand barrels per day", "data": [["202501", 9500], ["202502", "NA"]],
               "last_updated": "2025-03-08T03:00:00-05:00"}
    archive = io.BytesIO()
    with ZipFile(archive, "w") as zipped:
        zipped.writestr("INTL.txt", json.dumps({"category_id": 1}) + "\n" + json.dumps(payload) + "\n")
    updated, points = _eia_series(archive, wanted)[key]
    published = date.fromisoformat(updated[:10])
    with pytest.raises(ValueError, match="новее среза"):
        _rows(points, date(2022, 1, 1), date(2025, 3, 7), published)
    assert _rows(points, date(2022, 1, 1), published, published) == [["2025-01-01", 9.5, "2025-03-08", None]]
    wanted[key]["source_unit"] = "barrels per day"
    with pytest.raises(ValueError, match="неверная единица"):
        _eia_series(archive, wanted)


@pytest.mark.parametrize("points", [
    [(date(2022, 1, 2), 1.0), (date(2022, 1, 2), 2.0)],
    [(date(2022, 1, 2), float("nan"))],
    [(date(2022, 1, 2), float("inf"))],
])
def test_invalid_points_are_not_archived(points):
    with pytest.raises(ValueError, match="Некорректное наблюдение"):
        _rows(points, date(2022, 1, 1), date(2022, 1, 3), date(2022, 1, 3))
