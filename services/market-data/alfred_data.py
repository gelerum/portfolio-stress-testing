"""Архивные значения FRED и даты доступности каждой версии."""

import csv
import io
import re
from datetime import date
from math import isfinite
from functools import lru_cache
from time import monotonic
from urllib.parse import urlencode
from urllib.request import urlopen
from zipfile import ZipFile, is_zipfile


import requests


ALFRED_URL = "https://alfred.stlouisfed.org/series/downloaddata"
FRED_OBSERVATIONS_URL = "https://api.stlouisfed.org/fred/series/observations"


def load_alfred_history(fred_id: str, start: date, end: date, *, api_key: str):
    """Загружает все интервалы действия версий, а не один винтаж."""
    params = {
        "api_key": api_key, "series_id": fred_id, "file_type": "json", "output_type": 1,
        "observation_start": start.isoformat(), "observation_end": end.isoformat(),
        "realtime_start": start.isoformat(), "realtime_end": end.isoformat(),
        "limit": 100000,
    }
    offset = 0
    rows = []
    with requests.Session() as session:
        while True:
            try:
                response = session.get(FRED_OBSERVATIONS_URL, params={**params, "offset": offset}, timeout=60)
                response.raise_for_status()
                page = response.json()
            except (requests.RequestException, ValueError):
                # URL ответа может содержать ключ API.
                raise RuntimeError(f"Не удалось загрузить историю FRED для {fred_id}.") from None
            batch = page["observations"]
            for row in batch:
                day, first, last = (date.fromisoformat(row[key]) for key in (
                    "date", "realtime_start", "realtime_end",
                ))
                value = None if row["value"] == "." else float(row["value"])
                if not (start <= day <= end and day <= first <= last) or (
                    value is not None and not isfinite(value)
                ):
                    raise ValueError(f"FRED вернул некорректный интервал или значение для {fred_id}.")
                if first <= end:
                    rows.append((day, value, first, min(last, end)))
            offset += len(batch)
            if offset >= page["count"]:
                break
            if not batch:
                raise ValueError(f"История FRED для {fred_id} неполная.")
    rows.sort(key=lambda row: (row[0], row[2]))
    for previous, current in zip(rows, rows[1:]):
        if previous[0] == current[0] and previous[3] >= current[2]:
            raise ValueError(f"FRED вернул пересекающиеся версии для {fred_id}.")
    return rows


@lru_cache(maxsize=4)
def _archive_info(url, cache_interval):
    """Читает даты выпусков и доступный период наблюдений из формы ALFRED."""
    with urlopen(url, timeout=20) as response:
        html = response.read().decode("utf-8")
    vintages = re.search(r'<select id="form_selected_vintage_dates"[^>]*>(.*?)</select>', html, re.S)
    start = re.search(r'id="form_obs_start_date"[^>]*value="([\d-]+)"', html)
    end = re.search(r'id="form_obs_end_date"[^>]*value="([\d-]+)"', html)
    if not vintages or not start or not end:
        raise ValueError("В форме ALFRED не найдены даты ряда.")
    dates = re.findall(r'<option value="(\d{4}-\d{2}-\d{2})"', vintages[1])
    if not dates:
        raise ValueError("В форме ALFRED нет архивных выпусков.")
    return date.fromisoformat(start[1]), date.fromisoformat(end[1]), tuple(map(date.fromisoformat, dates))


def load_alfred(fred_id: str, start: date, end: date, as_of: date):
    """Возвращает дату наблюдения, значение и дату появления версии в ALFRED."""
    url = ALFRED_URL + "?" + urlencode({"seid": fred_id})
    first_day, last_day, dates = _archive_info(url, int(monotonic() // 300))
    vintage = max((published for published in dates if published <= as_of), default=None)
    if vintage is None:
        return []
    start = max(start, first_day)
    end = min(end, last_day, vintage)
    if end < start:
        return []
    fields = {
        "form[units]": "lin",
        "form[obs_start_date]": start.isoformat(),
        "form[obs_end_date]": end.isoformat(),
        "form[entered_vintage_dates]": vintage.isoformat(),
        "form[file_type]": "1",  # Наблюдения с датами начала и конца действия версии.
        "form[file_format]": "csv",
        "form[download_data]": "",
    }
    with urlopen(url, data=urlencode(fields).encode(), timeout=30) as response:
        data = response.read()
    archive_bytes = io.BytesIO(data)
    if not is_zipfile(archive_bytes):
        if b"No observations were retrieved using the specified options." in data:
            return []
        raise ValueError(f"ALFRED не вернул архив ряда {fred_id!r}.")
    with ZipFile(archive_bytes) as archive:
        files = [name for name in archive.namelist() if name.lower().startswith("obs.") and name.lower().endswith(".csv")]
        if len(files) != 1:
            raise ValueError(f"В архиве ALFRED не найден CSV ряда {fred_id!r}.")
        content = archive.read(files[0]).decode("utf-8-sig")

    reader = csv.DictReader(io.StringIO(content, newline=""))
    columns = {"period_start_date", fred_id, "realtime_start_date", "realtime_end_date"}
    if not columns.issubset(reader.fieldnames or []):
        raise ValueError(f"В CSV ALFRED отсутствуют обязательные столбцы ряда {fred_id!r}.")
    observations = []
    for row in reader:
        if any(row[column] is None for column in columns):
            raise ValueError(f"В CSV ALFRED есть неполная строка ряда {fred_id!r}.")
        value = row[fred_id]
        if value in {"", "."}:
            continue
        day = date.fromisoformat(row["period_start_date"])
        available = date.fromisoformat(row["realtime_start_date"])
        valid_through = row["realtime_end_date"]
        if not day <= available <= vintage or (valid_through and date.fromisoformat(valid_through) < vintage):
            raise ValueError(f"ALFRED вернул версию ряда {fred_id!r} вне даты оценки.")
        observations.append((day, float(value), available))
    return observations
