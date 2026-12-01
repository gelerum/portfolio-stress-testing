"""Выбор выпуска STEO из официального архива EIA."""

import re
from datetime import date, datetime
from functools import lru_cache
from time import monotonic
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen


ARCHIVE_URL = "https://www.eia.gov/outlooks/steo/outlook.php"


class NoSteoRelease(ValueError):
    """К дате оценки нет доступного выпуска в формате XLSX."""


@lru_cache(maxsize=1)
def _archive_releases(cache_interval):
    """Читает даты и реальные ссылки из строк архива. Кеш обновляется каждые пять минут."""
    with urlopen(ARCHIVE_URL, timeout=30) as response:
        html = response.read().decode("utf-8")
    releases = []
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.I | re.S):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.I | re.S)
        if len(cells) < 4:
            continue
        link = re.search(r"""href\s*=\s*["']([^"']+_base\.xlsx)["']""", cells[3], re.I)
        if not link:
            continue
        url = urljoin(ARCHIVE_URL, link[1])
        published = datetime.strptime(cells[1].strip(), "%m/%d/%Y").date()
        filename = urlsplit(url).path.rsplit("/", 1)[-1].lower()
        edition = filename.removesuffix("_base.xlsx")
        releases.append((published, url, edition))
    if not releases:
        raise ValueError("В таблице архива EIA не найдены ссылки на выпуски STEO.")
    return sorted(releases, reverse=True)


def list_steo_releases(as_of: date):
    """Перечисляет XLSX, опубликованные к as_of, от новых к старым."""
    for published, url, code in _archive_releases(int(monotonic() // 300)):
        if published <= as_of:
            yield {"published_at": published, "source_url": url, "edition": code}


def get_steo_release(as_of: date, *, edition: str | None = None) -> dict:
    """Выбирает последний XLSX, опубликованный к as_of, либо указанный архивный выпуск."""
    for release in list_steo_releases(as_of):
        if edition is None or edition == release["edition"]:
            return release
    raise NoSteoRelease(f"В архиве EIA нет подходящего выпуска XLSX на {as_of}.")
