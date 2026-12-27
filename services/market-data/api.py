"""Точка входа в Market Data для агента."""

import os
import sqlite3
from datetime import date
from pathlib import Path

from catalog import CATALOG
from history import HISTORY_START, HistoryUnavailable, open_history, read_series
from snapshots import NoDataAsOf
from web_discovery import DATASET, read_reference


def get_reference_data(dataset: str, as_of: str) -> dict:
    """Read reviewed reference editions, never coerce them into a market time series."""
    if dataset != DATASET:
        return {"error": {"code": "unknown_reference"}}
    try:
        cutoff = date.fromisoformat(as_of)
    except (TypeError, ValueError):
        return {"error": {"code": "invalid_request"}}
    path = Path(os.getenv("MARKET_REFERENCE_ARCHIVE", "data/verified-references.sqlite3"))
    try:
        return read_reference(path, cutoff)
    except (ValueError, sqlite3.Error):
        return {"error": {"code": "reference_unavailable"}}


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
    if first_day < HISTORY_START:
        raise ValueError(f"Дата start должна быть не раньше {HISTORY_START}.")
    if first_day > cutoff:
        raise ValueError("Дата start должна быть не позже as_of.")
    return list(dict.fromkeys(series_ids)), first_day, cutoff


def get_market_data(series_ids: list[str], start: str, as_of: str) -> dict:
    """Возвращает снимок всех запрошенных рядов на дату оценки.

    Читает только локальный архив. При ошибке возвращает код и пояснение.
    """
    try:
        ids, first_day, cutoff = _parse_request(series_ids, start, as_of)
    except ValueError as error:
        return {"error": {"code": "invalid_request", "message": str(error)}}
    for series_id in ids:
        if series_id not in CATALOG:
            return {"error": {"code": "unknown_series", "series_id": series_id, "message": "Ряд отсутствует в каталоге."}}

    try:
        archive = open_history(cutoff)
        series = {key: read_series(archive, key, first_day, cutoff, cutoff) for key in ids}
        return {"start": first_day.isoformat(), "as_of": cutoff.isoformat(),
                "through": cutoff.isoformat(), "series": series}
    except HistoryUnavailable as error:
        return {"error": {"code": "history_unavailable", "message": str(error)}}
    except NoDataAsOf as error:
        return {"error": {"code": "no_data_as_of", "series_id": error.series_id, "message": str(error)}}


def check_coverage(series_ids: list[str], start: str, as_of: str) -> dict:
    """Проверяет каждый ряд отдельно и возвращает число и границы доступных наблюдений."""
    try:
        ids, first_day, cutoff = _parse_request(series_ids, start, as_of)
    except ValueError as error:
        return {"error": {"code": "invalid_request", "message": str(error)}}

    try:
        archive = open_history(cutoff) if any(key in CATALOG for key in ids) else None
    except HistoryUnavailable as error:
        return {"error": {"code": "history_unavailable", "message": str(error)}}

    def read(series_id):
        if series_id not in CATALOG:
            return {"status": "unknown_series"}
        try:
            rows = read_series(archive, series_id, first_day, cutoff, cutoff)["observations"]
        except NoDataAsOf as error:
            if error.published_at is not None:
                return {"status": "not_yet_published", "published_at": error.published_at.isoformat()}
            return {"status": "no_data_as_of", "count": 0}
        return {
            "status": "available",
            "count": len(rows),
            "first_date": rows[0]["date"],
            "last_date": rows[-1]["date"],
        }

    return {"start": first_day.isoformat(), "as_of": cutoff.isoformat(),
            "series": {key: read(key) for key in ids}}
