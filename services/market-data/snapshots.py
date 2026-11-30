"""Снимки рыночных данных на дату оценки."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from catalog import CATALOG, get_series
from loaders import load_observations
from steo_releases import NoSteoRelease


class NoDataAsOf(ValueError):
    """У ряда нет доступных наблюдений за запрошенный период."""

    def __init__(self, series_id: str, as_of: date, *, published_at: date | None = None):
        self.series_id = series_id
        self.published_at = published_at
        super().__init__(f"У ряда {series_id!r} нет наблюдений, доступных на {as_of}.")


def map_series(series_ids, read):
    """Обрабатывает ряды в порядке запроса и параллельно загружает котировки."""
    ids = list(dict.fromkeys(series_ids))
    tickers = [series_id for series_id in ids if CATALOG.get(series_id, {}).get("provider") == "tinvest"]
    if len(tickers) < 2:
        return {series_id: read(series_id) for series_id in ids}

    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = {series_id: pool.submit(read, series_id) for series_id in tickers}
        return {
            series_id: pending[series_id].result() if series_id in pending else read(series_id)
            for series_id in ids
        }


def build_snapshot(series_ids, start: date, as_of: date, *, through: date | None = None) -> dict:
    """Собирает наблюдения, доступные к as_of, и сохраняет сведения об источниках."""
    if through is None:
        through = as_of
    if not start <= through <= as_of:
        raise ValueError("Даты снимка должны удовлетворять start ≤ through ≤ as_of.")

    def read(series_id):
        try:
            spec = get_series(series_id, as_of=as_of)
        except NoSteoRelease:
            raise NoDataAsOf(series_id, as_of) from None
        published_at = spec.get("published_at")
        if published_at is not None and published_at > as_of:
            raise NoDataAsOf(series_id, as_of, published_at=published_at)
        observations = []
        for day, value, known_on in load_observations(series_id, spec, start, through):
            if known_on <= as_of:
                observations.append({"date": day.isoformat(), "value": value, "available_at": known_on.isoformat()})
        if not observations:
            raise NoDataAsOf(series_id, as_of)

        return {
            "provider": spec["provider"],
            "source_url": spec["source_url"],
            "unit": spec["unit"],
            "frequency": spec["frequency"],
            "published_at": published_at.isoformat() if published_at else None,
            "params": spec["params"].copy(),
            "observations": observations,
        }

    return {
        "as_of": as_of.isoformat(),
        "start": start.isoformat(),
        "through": through.isoformat(),
        "series": map_series(series_ids, read),
    }


def save_snapshot(snapshot: dict, path: Path) -> None:
    """Записывает снимок в JSON, пригодный для повторного запуска симуляции."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False)
    path.write_text(content + "\n", encoding="utf-8")
