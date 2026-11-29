"""Загрузка наблюдений для рядов из каталога Market Data."""

import csv
import io
import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from catalog import get_series
from steo_releases import NoSteoRelease


FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
T_INVEST_API = "https://invest-public-api.tbank.ru/rest/tinkoff.public.invest.api.contract.v1."
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def load_series(series_id: str, start: date, end: date, *, as_of: date | None = None) -> list[tuple[date, float]]:
    """Возвращает пары (дата, значение) за период включительно, по возрастанию даты.

    Для месячных и квартальных наблюдений используется первый день периода.
    Для STEO выпуск выбирается на as_of, по умолчанию на конец периода.
    """
    if start > end:
        raise ValueError("Дата начала должна быть не позже даты окончания.")

    cutoff = end if as_of is None else as_of
    try:
        series = get_series(series_id, as_of=cutoff)
    except NoSteoRelease:
        return []
    if series["provider"] == "eia_steo" and series["published_at"] > cutoff:
        return []
    return load_observations(series_id, series, start, end)


def load_observations(series_id, series, start, end):
    """Загружает наблюдения из выбранного для ряда источника."""
    provider = series["provider"]
    try:
        if provider == "fred":
            points = _load_fred(series["params"]["fred_id"], start, end)
        elif provider == "cbr":
            points = _load_cbr(series, start, end)
        elif provider == "eia_hormuz":
            points = _load_hormuz(series)
        elif provider == "eia_steo":
            points = _load_steo(series)
        elif provider == "tinvest":
            points = _load_tinvest(series["params"], start, end)
        else:
            raise ValueError(f"У ряда {series_id!r} неизвестный поставщик {provider!r}.")
    except HTTPError as error:
        raise RuntimeError(f"Ошибка загрузки ряда {series_id!r} ({provider}): HTTP {error.code}.") from None

    points_in_range = [(day, value) for day, value in points if start <= day <= end]
    return sorted(points_in_range)


def _load_cbr(series, start, end):
    """Читает официальный курс за единицу валюты по датам вступления в силу."""
    params = series["params"]
    start = max(start, date.fromisoformat(params["first_date"]))
    if start > end:
        return []
    query = urlencode({
        "VAL_NM_RQ": params["currency_id"],
        "date_req1": start.strftime("%d/%m/%Y"),
        "date_req2": end.strftime("%d/%m/%Y"),
    }, safe="/")
    with urlopen(series["source_url"] + "?" + query, timeout=30) as response:
        root = ElementTree.parse(response).getroot()
    if root.tag != "ValCurs" or root.get("ID") != params["currency_id"]:
        raise ValueError("Банк России вернул неожиданный ответ на запрос курса.")

    points = []
    for row in root.findall("Record"):
        day = datetime.strptime(row.attrib["Date"], "%d.%m.%Y").date()
        nominal = int(row.findtext("Nominal", ""))
        value = float(row.findtext("Value", "").replace(",", "."))
        if nominal <= 0 or not 0 < value < float("inf"):
            raise ValueError("В ответе Банка России неверный номинал или курс.")
        points.append((day, value / nominal))
    return points


def _load_fred(fred_id, start, end):
    """Загружает наблюдения из FRED за указанный период и пропускает пустые значения."""
    query = urlencode({"id": fred_id, "cosd": start, "coed": end})
    with urlopen(f"{FRED_CSV_URL}?{query}", timeout=20) as response:
        csv_bytes = response.read()

    csv_text = csv_bytes.decode("utf-8-sig")
    csv_file = io.StringIO(csv_text, newline="")
    reader = csv.DictReader(csv_file)
    columns = reader.fieldnames or []
    if "observation_date" not in columns or fred_id not in columns:
        raise ValueError(f"В ответе FRED отсутствуют колонки даты и ряда {fred_id!r}.")

    points = []
    for row in reader:
        raw_value = row[fred_id]
        if raw_value in {None, "", "."}:
            continue
        day = date.fromisoformat(row["observation_date"])
        value = float(raw_value)
        points.append((day, value))
    return points


def _open_workbook(url):
    """Скачивает файл Excel и открывает его в режиме чтения."""
    from openpyxl import load_workbook

    with urlopen(url, timeout=20) as response:
        workbook_bytes = response.read()

    workbook_file = io.BytesIO(workbook_bytes)
    return load_workbook(workbook_file, read_only=True, data_only=True)


def _load_hormuz(series):
    """Читает квартальные данные EIA о потоке нефти через Ормузский пролив."""
    params = series["params"]
    workbook = _open_workbook(series["source_url"])
    try:
        rows = list(workbook[params["sheet"]].values)
    finally:
        workbook.close()

    values = None
    for row in rows:
        if row[1] == params["series"]:
            values = row
            break
    if values is None:
        raise ValueError(f"В файле EIA отсутствует ряд {params['series']!r}.")

    points = []
    for label, value in zip(rows[2], values):
        if not isinstance(label, str) or not isinstance(value, (int, float)):
            continue
        quarter = re.fullmatch(r"([1-4])Q(\d{2})", label)
        if quarter is None:
            continue
        quarter_number = int(quarter.group(1))
        year = 2000 + int(quarter.group(2))
        month = 3 * quarter_number - 2
        day = date(year, month, 1)
        points.append((day, float(value)))
    return points


def _load_steo(series):
    """Читает исторические месячные значения из архивного выпуска EIA STEO."""
    series_code = series["params"]["series"]
    workbook = _open_workbook(series["source_url"])
    try:
        table = list(workbook["3atab"].values)
        last_month = None
        for row in workbook["Dates"].values:
            if str(row[0]).startswith("Last Historical Month"):
                last_month = row[3]
                break
    finally:
        workbook.close()

    if not isinstance(last_month, int):
        raise ValueError("В выпуске EIA STEO не указан последний исторический месяц.")
    values = None
    for row in table:
        if row[0] == series_code:
            values = row
            break
    if values is None:
        raise ValueError(f"В выпуске EIA STEO отсутствует ряд {series_code!r}.")

    points = []
    for index, year in enumerate(table[2]):
        if not isinstance(year, int) or not 1900 <= year <= 2200 or table[3][index] != "Jan":
            continue
        for month, label in enumerate(MONTHS, start=1):
            column = index + month - 1
            if year * 100 + month > last_month or column >= len(values):
                break
            value = values[column]
            if table[3][column] == label and isinstance(value, (int, float)):
                points.append((date(year, month, 1), float(value)))
    return points


def _load_tinvest(params, start, end):
    """Загружает цены закрытия из дневных свечей Т-Инвестиций за указанный период."""
    from dotenv import dotenv_values

    token = os.environ.get("T_INVEST_TOKEN")
    if not token:
        env_path = Path(__file__).with_name(".env")
        settings = dotenv_values(env_path)
        token = settings.get("T_INVEST_TOKEN")
    if not token:
        raise ValueError("Укажите T_INVEST_TOKEN в services/market-data/.env или в окружении.")

    method = "EtfBy" if params["kind"] == "etf" else "ShareBy"
    instrument_request = {
        "idType": "INSTRUMENT_ID_TYPE_TICKER",
        "id": params["ticker"],
        "classCode": params["class_code"],
    }
    instrument_response = _invest_call(f"InstrumentsService/{method}", instrument_request, token)
    instrument_uid = instrument_response["instrument"]["uid"]

    prices = {}
    while start <= end:
        stop = min(start + timedelta(days=180), end + timedelta(days=1))
        response = _invest_call("MarketDataService/GetCandles", {
            "instrumentId": instrument_uid,
            "interval": "CANDLE_INTERVAL_DAY",
            "from": f"{start}T00:00:00Z",
            "to": f"{stop}T00:00:00Z",
        }, token)
        for candle in response.get("candles", []):
            day = date.fromisoformat(candle["time"][:10])
            if not start <= day < stop or not candle.get("isComplete", True):
                continue
            close = candle["close"]
            units = int(close.get("units", 0))
            nanos = close.get("nano", 0)
            value = units + nanos / 1e9
            if value > 0:
                prices[day] = value
        start = stop
    return prices.items()


def _invest_call(method, payload, token):
    """Отправляет запрос к API Т-Инвестиций и разбирает ответ JSON."""
    request = Request(
        T_INVEST_API + method,
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urlopen(request, timeout=20) as response:
        return json.load(response)
