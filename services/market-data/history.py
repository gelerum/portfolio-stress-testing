"""Отдельное обновление архива и чтение снимков без сети."""

import argparse
import hashlib
import hmac
import json
import re
import os
from datetime import date
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from alfred_data import load_alfred_history
from catalog import CATALOG, CBR_RATE_SERIES, ISSUER_CREDIT_ARCHIVE
from loaders import load_cbr_rate_observations, load_observations
from market_settings import market_settings
from snapshots import NoDataAsOf, map_series
from steo_releases import list_steo_releases

HISTORY_START = date(2022, 1, 1)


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


def _cbr_versions(through):
    result = {}
    for series_id, observations in load_cbr_rate_observations(HISTORY_START, through).items():
        if not observations:
            raise ValueError(f"Банк России не вернул историю для {series_id}.")
        result[series_id] = [_version(CATALOG[series_id], [
            [day.isoformat(), value, known.isoformat(), None] for day, value, known in observations
        ])]
    return result


def refresh_history(path: Path, *, through: date | None = None, rates_only: bool = False):
    """Загружает каталог целиком или отдельный архив ставок; заменяет JSON атомарно."""
    today = date.today()
    through = today if through is None else through
    if not HISTORY_START <= through <= today:
        raise ValueError(f"Дата загрузки должна быть между {HISTORY_START} и {today}.")
    if path.exists():
        with path.open(encoding="utf-8") as file:
            existing_ids = json.load(file)["series"].keys()
        if existing_ids & ISSUER_CREDIT_ARCHIVE.keys():
            raise ValueError("Импортированный кредитный архив нельзя заменять обновлением провайдеров.")
        if rates_only and existing_ids - CBR_RATE_SERIES.keys():
            raise ValueError("Для --rates-only укажите отдельный путь, не полный архив.")
    if rates_only:
        _write_history(path, through, _cbr_versions(through))
        return
    key = market_settings().get("FRED_API_KEY")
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

    series = map_series((series_id for series_id in CATALOG
                         if series_id not in CBR_RATE_SERIES and series_id not in ISSUER_CREDIT_ARCHIVE), load)
    series.update(_cbr_versions(through))
    _write_history(path, through, series)


def _write_history(path, through, series):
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
def _read_history(path, identity, pinned_sha256=None):
    if pinned_sha256 is not None:
        with path.open("rb") as file:
            raw = file.read(4 * 1024 * 1024 + 1)
        if (len(raw) > 4 * 1024 * 1024 or not re.fullmatch(r"[0-9a-f]{64}", pinned_sha256)
                or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), pinned_sha256)):
            raise ValueError("Pinned Market Data archive digest mismatch.")
        archive = json.loads(raw)
    else:
        with path.open(encoding="utf-8") as file:
            archive = json.load(file)
    if archive["schema_version"] != 1 or archive["start"] != HISTORY_START.isoformat():
        raise ValueError("Неподдерживаемый формат локального архива Market Data.")
    return archive


def open_history(as_of: date, *, path: Path | None = None):
    pinned_sha256 = os.getenv("MARKET_DATA_HISTORY_SHA256") if path is None else None
    path = (history_path() if path is None else path).resolve()
    try:
        stat = path.stat()
        archive = _read_history(path, (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size),
                                pinned_sha256)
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
    parser.add_argument("--path", type=Path)
    parser.add_argument("--through", type=date.fromisoformat, default=None)
    parser.add_argument("--rates-only", action="store_true", help="Отдельный архив ставки и кривой ОФЗ")
    args = parser.parse_args()
    path = args.path or (history_path().with_name("cbr-rates-history.json") if args.rates_only else history_path())
    refresh_history(path, through=args.through, rates_only=args.rates_only)
    print(f"Архив сохранён: {path}")


if __name__ == "__main__":
    main()
