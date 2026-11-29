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
        if "edition" not in spec["params"]
    ]


def _parse_request(series_ids, start, as_of):
    """Проверяет поля запроса и переводит даты в формат снимка."""
    if not isinstance(series_ids, list) or not series_ids:
        raise ValueError("Передайте непустой список series_ids.")
    for series_id in series_ids:
        if not isinstance(series_id, str):
            raise ValueError("Идентификатор ряда должен быть строкой.")
    try:
        first_day = date.fromisoformat(start)
        cutoff = date.fromisoformat(as_of)
    except (TypeError, ValueError):
        raise ValueError("Передайте даты в формате ГГГГ-ММ-ДД.") from None
    if first_day > cutoff:
        raise ValueError("Дата start должна быть не позже as_of.")
    return list(dict.fromkeys(series_ids)), first_day, cutoff


def get_market_data(series_ids: list[str], start: str, as_of: str) -> dict:
    """Возвращает снимок всех запрошенных рядов на дату оценки.

    Даты передаются строками в формате ГГГГ-ММ-ДД. При ошибке запроса
    результат содержит поле error с кодом и пояснением. Ошибки загрузчика
    передаются вызывающей стороне как исключения.
    """
    try:
        ids, first_day, cutoff = _parse_request(series_ids, start, as_of)
    except ValueError as error:
        return {"error": {"code": "invalid_request", "message": str(error)}}
    for series_id in ids:
        if series_id not in CATALOG:
            return {"error": {"code": "unknown_series", "series_id": series_id, "message": "Ряд отсутствует в каталоге."}}

    try:
        return build_snapshot(ids, first_day, cutoff)
    except NoDataAsOf as error:
        return {"error": {"code": "no_data_as_of", "series_id": error.series_id, "message": str(error)}}


def check_coverage(series_ids: list[str], start: str, as_of: str) -> dict:
    """Проверяет каждый ряд отдельно и возвращает число и границы доступных наблюдений."""
    try:
        ids, first_day, cutoff = _parse_request(series_ids, start, as_of)
    except ValueError as error:
        return {"error": {"code": "invalid_request", "message": str(error)}}

    results = {}
    for series_id in ids:
        if series_id not in CATALOG:
            results[series_id] = {"status": "unknown_series"}
            continue
        try:
            snapshot = build_snapshot([series_id], first_day, cutoff)
        except NoDataAsOf as error:
            if error.published_at is not None:
                results[series_id] = {"status": "not_yet_published", "published_at": error.published_at.isoformat()}
                continue
            results[series_id] = {"status": "no_data_as_of", "count": 0}
            continue
        except Exception:
            # Ошибка отдельного загрузчика должна позволять проверить остальные ряды.
            results[series_id] = {"status": "source_error", "provider": CATALOG[series_id]["provider"]}
            continue
        rows = snapshot["series"][series_id]["observations"]
        results[series_id] = {
            "status": "available",
            "count": len(rows),
            "first_date": rows[0]["date"],
            "last_date": rows[-1]["date"],
        }
    return {"start": first_day.isoformat(), "as_of": cutoff.isoformat(), "series": results}
