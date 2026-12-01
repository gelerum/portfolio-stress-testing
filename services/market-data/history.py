"""Отдельное обновление архива и чтение снимков без сети."""

import argparse
import json
import os
from datetime import date
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from dotenv import dotenv_values

from alfred_data import load_alfred_history
from catalog import CATALOG
from loaders import load_observations
from snapshots import NoDataAsOf, map_series
from steo_releases import list_steo_releases


HISTORY_START = date(2022, 1, 1)
ENV_FILE = Path(__file__).with_name(".env")


class HistoryUnavailable(ValueError):
    """Локальный архив не покрывает запрос или ещё не загружен."""


def history_path() -> Path:
    return Path(os.getenv("MARKET_DATA_HISTORY_PATH", "data/market-history.json"))


def _version(spec, rows):
    published = spec.get("published_at")
    return {
        **{key: spec[key] for key in ("provider", "source_url", "unit", "frequency", "params")},
        "published_at": published.isoformat() if published else None,
        "observations": rows,
    }


def refresh_history(path: Path, *, through: date | None = None):
    """Загружает каталог целиком; заменяет JSON только после успешной загрузки."""
    today = date.today()
    through = today if through is None else through
    if not HISTORY_START <= through <= today:
        raise ValueError(f"Дата загрузки должна быть между {HISTORY_START} и {today}.")
    key = os.getenv("FRED_API_KEY") or dotenv_values(ENV_FILE).get("FRED_API_KEY")
    if not key:
        raise ValueError("Укажите FRED_API_KEY для загрузки истории ALFRED.")

    releases = list(list_steo_releases(through))
    # Достаточно последнего выпуска до начала истории и всех последующих.
    recent = [release for release in releases if release["published_at"] >= HISTORY_START]
    baseline = next((release for release in releases if release["published_at"] < HISTORY_START), None)
    versions = recent + ([baseline] if baseline is not None else [])

    def load(series_id):
        spec = CATALOG[series_id]
        if spec["provider"] == "fred":
            rows = load_alfred_history(spec["params"]["fred_id"], HISTORY_START, through, api_key=key)
            if not rows:
                raise ValueError(f"FRED не вернул историю для {series_id}.")
            return [_version(spec, [[d.isoformat(), v, first.isoformat(), last.isoformat()]
                                    for d, v, first, last in rows])]

        candidates = [spec]
        if spec["provider"] == "eia_steo":
            edition = spec["params"].get("edition")
            candidates = [
                {**spec, "published_at": r["published_at"], "source_url": r["source_url"],
                 "params": {**spec["params"], "edition": r["edition"]}}
                for r in (releases if edition else versions) if edition is None or r["edition"] == edition
            ]
        result = []
        for version in candidates:
            published = version.get("published_at")
            rows = [] if published is not None and published > through else load_observations(
                series_id, version, HISTORY_START, through,
            )
            result.append(_version(version, [[d.isoformat(), v, known.isoformat(), None]
                                             for d, v, known in rows]))
        return result

    series = map_series(CATALOG, load)
    archive = {"schema_version": 1, "start": HISTORY_START.isoformat(), "through": through.isoformat(),
               "series": series}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            tmp = Path(file.name)
            json.dump(archive, file, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            file.write("\n")
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


@lru_cache(maxsize=2)
def _read_history(path, identity):
    with path.open(encoding="utf-8") as file:
        archive = json.load(file)
    if archive["schema_version"] != 1 or archive["start"] != HISTORY_START.isoformat():
        raise ValueError("Неподдерживаемый формат локального архива Market Data.")
    return archive


def open_history(as_of: date, *, path: Path | None = None):
    path = (history_path() if path is None else path).resolve()
    try:
        stat = path.stat()
        archive = _read_history(path, (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size))
    except (OSError, ValueError, KeyError) as error:
        raise HistoryUnavailable(f"Локальный архив {path} недоступен. Запустите обновление Market Data.") from error
    if as_of.isoformat() > archive["through"]:
        raise HistoryUnavailable(f"Архив загружен только по {archive['through']}. Обновите Market Data.")
    return archive


def read_series(archive, series_id, start: date, as_of: date, through: date):
    if not HISTORY_START <= start <= through <= as_of:
        raise ValueError(f"Даты должны удовлетворять {HISTORY_START} ≤ start ≤ through ≤ as_of.")
    first, end, cutoff = (day.isoformat() for day in (start, through, as_of))
    versions = archive["series"].get(series_id, [])
    version = next((v for v in versions if not v["published_at"] or v["published_at"] <= cutoff), None)
    if version is None:
        published = min((v["published_at"] for v in versions), default=None)
        raise NoDataAsOf(series_id, as_of, published_at=date.fromisoformat(published) if published else None)
    observations = [
        {"date": day, "value": value, "available_at": available}
        for day, value, available, valid_through in version["observations"]
        if first <= day <= end and available <= cutoff and (valid_through is None or cutoff <= valid_through)
        and value is not None
    ]
    if not observations:
        raise NoDataAsOf(series_id, as_of)
    return {**version, "params": version["params"].copy(), "observations": observations}


def main():
    parser = argparse.ArgumentParser(description="Загрузить локальный архив Market Data с 2022-01-01")
    parser.add_argument("--path", type=Path, default=history_path())
    parser.add_argument("--through", type=date.fromisoformat, default=None)
    args = parser.parse_args()
    refresh_history(args.path, through=args.through)
    print(f"Архив сохранён: {args.path}")


if __name__ == "__main__":
    main()
