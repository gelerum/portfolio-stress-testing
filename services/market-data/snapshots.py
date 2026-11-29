"""Снимки рыночных данных на дату оценки."""

import json
from datetime import date
from pathlib import Path

from catalog import get_series, observation_available_at
from loaders import load_observations
from steo_releases import NoSteoRelease


class NoDataAsOf(ValueError):
    """У ряда нет доступных наблюдений за запрошенный период."""

    def __init__(self, series_id: str, as_of: date, *, published_at: date | None = None):
        self.series_id = series_id
        self.published_at = published_at
        super().__init__(f"У ряда {series_id!r} нет наблюдений, доступных на {as_of}.")


def build_snapshot(series_ids, start: date, as_of: date, *, through: date | None = None) -> dict:
    """Собирает наблюдения, доступные к as_of, и сохраняет сведения об источниках."""
    if through is None:
        through = as_of
    if not start <= through <= as_of:
        raise ValueError("Даты снимка должны удовлетворять start ≤ through ≤ as_of.")

    series = {}
    for series_id in series_ids:
        try:
            spec = get_series(series_id, as_of=as_of)
        except NoSteoRelease:
            raise NoDataAsOf(series_id, as_of) from None
        published_at = spec.get("published_at")
        if published_at is not None and published_at > as_of:
            raise NoDataAsOf(series_id, as_of, published_at=published_at)
        observations = []
        for day, value in load_observations(series_id, spec, start, through):
            known_on = observation_available_at(spec, day)
            if known_on <= as_of:
                observations.append({"date": day.isoformat(), "value": value, "available_at": known_on.isoformat()})
        if not observations:
            raise NoDataAsOf(series_id, as_of)

        series[series_id] = {
            "provider": spec["provider"],
            "source_url": spec["source_url"],
            "unit": spec["unit"],
            "frequency": spec["frequency"],
            "published_at": published_at.isoformat() if published_at else None,
            "params": spec["params"].copy(),
            "observations": observations,
        }
    return {"as_of": as_of.isoformat(), "start": start.isoformat(), "through": through.isoformat(), "series": series}


def save_snapshot(snapshot: dict, path: Path) -> None:
    """Записывает снимок в JSON, пригодный для повторного запуска симуляции."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False)
    path.write_text(content + "\n", encoding="utf-8")
