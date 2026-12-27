"""Отдельное обновление архива и чтение снимков без сети."""

import argparse
import fcntl
import hashlib
import hmac
import json
import os
import re
from contextlib import contextmanager
from datetime import date
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from alfred_data import load_alfred_history
from catalog import CATALOG, CBR_RATE_SERIES, ISSUER_CREDIT_ARCHIVE
from gpr_data import GPR_CATALOG
from loaders import load_cbr_rate_observations, load_observations
from market_settings import market_settings
from public_context import PUBLIC_CONTEXT, load_public_context
from snapshots import NoDataAsOf, map_series
from steo_releases import list_steo_releases

HISTORY_START = date(2022, 1, 1)
MAX_PINNED_ARCHIVE_BYTES = 64 * 1024 * 1024  # Multiple GPR vintages can exceed the old 4 MiB limit.


@contextmanager
def archive_write_lock(path: Path):
    """Serialize complete archive read–merge–replace transactions across processes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    fd = os.open(lock_path, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW, 0o666)
    with os.fdopen(fd, "rb") as lockfile:
        fcntl.flock(lockfile, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lockfile, fcntl.LOCK_UN)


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
    with archive_write_lock(path):
        return _refresh_history(path, through=through, rates_only=rates_only)


def _refresh_history(path, *, through, rates_only):
    today = date.today()
    through = today if through is None else through
    if not HISTORY_START <= through <= today:
        raise ValueError(f"Дата загрузки должна быть между {HISTORY_START} и {today}.")
    existing = {}
    if path.exists():
        with path.open(encoding="utf-8") as file:
            existing = json.load(file)["series"]
        existing_ids = existing.keys()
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
            cutoff = through.isoformat()
            if (spec["provider"] == "tinvest"
                    and not any(HISTORY_START <= day <= through and value is not None for day, value, _ in rows)
                    and any(day <= cutoff and value is not None
                            for old in existing.get(series_id, ()) for day, value, *_ in old["observations"])):
                raise ValueError(f"T-Invest не вернул историю для {series_id}; существующий архив сохранён.")
            result.append(_version(version, [[d.isoformat(), v, known.isoformat(), None]
                                             for d, v, known in rows]))
        return result

    skipped = CBR_RATE_SERIES.keys() | ISSUER_CREDIT_ARCHIVE.keys() | PUBLIC_CONTEXT.keys() | GPR_CATALOG.keys()
    series = map_series((series_id for series_id in CATALOG if series_id not in skipped), load)
    series.update(_cbr_versions(through))
    series.update({key: versions for key, versions in existing.items() if key in PUBLIC_CONTEXT
                   and versions and versions[0]["published_at"] <= through.isoformat()})
    series.update({key: retained for key, versions in existing.items() if key in GPR_CATALOG
                   and (retained := [v for v in versions if v["published_at"] <= through.isoformat()])})
    _write_history(path, through, series)


def enrich_public_context(path: Path, *, missing_only: bool = False):
    """Refresh public context without changing the existing archive's as-of horizon."""
    with archive_write_lock(path):
        return _enrich_public_context(path, missing_only=missing_only)


def _enrich_public_context(path, *, missing_only):
    with path.open(encoding="utf-8") as file:
        raw_stat = os.fstat(file.fileno())
        archive = json.load(file)
    series = archive["series"]
    core_ids = CATALOG.keys() - CBR_RATE_SERIES.keys() - PUBLIC_CONTEXT.keys() - GPR_CATALOG.keys() - ISSUER_CREDIT_ARCHIVE.keys()
    if (archive["schema_version"] != 1 or archive["start"] != HISTORY_START.isoformat()
            or series.keys() & ISSUER_CREDIT_ARCHIVE.keys() or not series.keys() & core_ids):
        raise ValueError("Для пополнения нужен основной архив Market Data, не архив ставок или кредитный пилот.")
    through = date.fromisoformat(archive["through"])
    if not HISTORY_START <= through <= date.today():
        raise ValueError("Некорректная дата основного архива Market Data.")
    expected = PUBLIC_CONTEXT.keys()
    if missing_only:
        missing = tuple(key for key in PUBLIC_CONTEXT if key not in series)
        if not missing:
            return
        expected = set(missing)
        loaded = load_public_context(HISTORY_START, through, series_ids=missing)
    else:
        loaded = load_public_context(HISTORY_START, through)
    if loaded.keys() != expected:
        raise ValueError("Неполный набор публичных рядов Market Data.")
    current = path.stat()
    if ((current.st_dev, current.st_ino, current.st_ctime_ns, current.st_size)
            != (raw_stat.st_dev, raw_stat.st_ino, raw_stat.st_ctime_ns, raw_stat.st_size)):
        raise ValueError("Архив Market Data изменился во время загрузки. Повторите команду.")
    series.update({key: [_version(spec, rows)] for key, (spec, rows) in loaded.items()})
    _write_history(path, through, series)


def _write_history(path, through, series):
    archive = {"schema_version": 1, "start": HISTORY_START.isoformat(), "through": through.isoformat(),
               "series": series}
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        existing = path.stat()
    except FileNotFoundError:
        existing = None
    tmp = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            tmp = Path(file.name)
            json.dump(archive, file, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            file.write("\n")
            file.flush()
            # Keep the provisioned reader group without broadening to world access.
            if existing is not None and existing.st_mode & 0o040:
                if os.fstat(file.fileno()).st_gid != existing.st_gid:
                    os.fchown(file.fileno(), -1, existing.st_gid)
                os.fchmod(file.fileno(), 0o640)
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


@lru_cache(maxsize=2)
def _read_history(path, identity, pinned_sha256=None):
    if pinned_sha256 is not None:
        with path.open("rb") as file:
            raw = file.read(MAX_PINNED_ARCHIVE_BYTES + 1)
        if (len(raw) > MAX_PINNED_ARCHIVE_BYTES or not re.fullmatch(r"[0-9a-f]{64}", pinned_sha256)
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
    default_archive = path is None
    pinned_sha256 = os.getenv("MARKET_DATA_HISTORY_SHA256") if default_archive else None
    path = (history_path() if default_archive else path).resolve()
    try:
        stat = path.stat()
        archive = _read_history(path, (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size),
                                pinned_sha256)
    except (OSError, ValueError, KeyError) as error:
        raise HistoryUnavailable(f"Локальный архив {path} недоступен. Запустите обновление Market Data.") from error
    if as_of.isoformat() > archive["through"]:
        raise HistoryUnavailable(f"Архив загружен только по {archive['through']}. Обновите Market Data.")
    if default_archive and pinned_sha256 is None:
        from close_recovery import Store, configured_path
        recovery = configured_path()
        if recovery is not None:
            return {**archive, 'verified_closes': Store(recovery).observations(as_of)}
    return archive


def read_series(archive, series_id, start: date, as_of: date, through: date):
    if not HISTORY_START <= start <= through <= as_of:
        raise ValueError(f"Даты должны удовлетворять {HISTORY_START} ≤ start ≤ through ≤ as_of.")
    first, end, cutoff = (day.isoformat() for day in (start, through, as_of))
    versions = archive["series"].get(series_id, [])
    if series_id in GPR_CATALOG:
        versions = [v for v in versions if v.get("params", {}).get("publication_evidence", {}).get("kind")
                    in {"github_public_master_push", "first_retrieval"}]
    version = next((v for v in versions if not v["published_at"] or v["published_at"] <= cutoff), None)
    recovered = [row for row in archive.get('verified_closes', {}).get(series_id, ())
                 if first <= row['day'] <= end and row['available'] <= cutoff]
    if version is None:
        if not recovered:
            published = min((v["published_at"] for v in versions), default=None)
            raise NoDataAsOf(series_id, as_of, published_at=date.fromisoformat(published) if published else None)
        version = {**CATALOG[series_id], 'provider': 'MOEX ISS', 'source_url': recovered[0]['source'],
                   'published_at': None, 'observations': []}
    observations = [
        {"date": day, "value": value, "available_at": available}
        for day, value, available, valid_through in version["observations"]
        if first <= day <= end and available <= cutoff and (valid_through is None or cutoff <= valid_through)
        and value is not None
    ]
    native_days = {row['date'] for row in observations}
    additions = [{'date': row['day'], 'value': float(row['value']), 'available_at': row['available'],
                  'source': row['source'], 'source_sha256': [row['search_sha256'], row['verify_sha256']]}
                 for row in recovered if row['day'] not in native_days]
    if not observations and not additions:
        raise NoDataAsOf(series_id, as_of)
    extra = {}
    if additions:
        extra['source_url'] = ', '.join(dict.fromkeys([version['source_url'], additions[0]['source']]))
    return {**version, **extra, 'params': version['params'].copy(),
            'observations': sorted(observations + additions, key=lambda row: row['date'])}


def main():
    parser = argparse.ArgumentParser(description="Загрузить локальный архив Market Data с 2022-01-01")
    parser.add_argument("--path", type=Path)
    parser.add_argument("--through", type=date.fromisoformat, default=None)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--rates-only", action="store_true", help="Отдельный архив ставки и кривой ОФЗ")
    modes.add_argument("--public-context", action="store_true", help="Дополнить основной архив без API-ключей")
    parser.add_argument("--missing-only", action="store_true", help="Загрузить только ещё не добавленные публичные ряды")
    args = parser.parse_args()
    if args.missing_only and not args.public_context:
        parser.error("--missing-only требует --public-context.")
    path = args.path or (history_path().with_name("cbr-rates-history.json") if args.rates_only else history_path())
    if args.public_context:
        if args.through is not None:
            parser.error("--public-context использует дату уже загруженного архива.")
        enrich_public_context(path, missing_only=args.missing_only)
    else:
        refresh_history(path, through=args.through, rates_only=args.rates_only)
    print(f"Архив сохранён: {path}")


if __name__ == "__main__":
    main()
