"""Точка входа в Market Data для агента."""

from datetime import date

from catalog import CATALOG
from snapshots import NoDataAsOf, build_snapshot


def list_series() -> list[dict]:
    """Возвращает идентификатор, описание, единицу и частоту каждого ряда."""
    return [
        {
            "id": series_id,
            "description": spec["description"],
            "unit": spec["unit"],
            "frequency": spec["frequency"],
        }
        for series_id, spec in CATALOG.items()
    ]


def get_market_data(series_ids: list[str], start: str, as_of: str) -> dict:
    """Возвращает снимок всех запрошенных рядов на дату оценки.

    Даты передаются строками в формате ГГГГ-ММ-ДД. При ошибке запроса
    результат содержит поле error с кодом и пояснением. Ошибки загрузчика
    передаются вызывающей стороне как исключения.
    """
    if not isinstance(series_ids, list) or not series_ids:
        return {"error": {"code": "invalid_request", "message": "Передайте непустой список series_ids."}}

    for series_id in series_ids:
        if not isinstance(series_id, str):
            return {"error": {"code": "invalid_request", "message": "Идентификатор ряда должен быть строкой."}}
        if series_id not in CATALOG:
            return {"error": {"code": "unknown_series", "series_id": series_id, "message": "Ряд отсутствует в каталоге."}}

    try:
        first_day = date.fromisoformat(start)
        cutoff = date.fromisoformat(as_of)
    except (TypeError, ValueError):
        return {"error": {"code": "invalid_request", "message": "Передайте даты в формате ГГГГ-ММ-ДД."}}
    if first_day > cutoff:
        return {"error": {"code": "invalid_request", "message": "Дата start должна быть не позже as_of."}}

    try:
        return build_snapshot(list(dict.fromkeys(series_ids)), first_day, cutoff)
    except NoDataAsOf as error:
        return {"error": {"code": "no_data_as_of", "series_id": error.series_id, "message": str(error)}}
