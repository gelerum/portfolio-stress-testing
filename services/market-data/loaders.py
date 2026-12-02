"""Загрузка наблюдений для рядов из каталога Market Data."""

import io
import re
from datetime import date, datetime, timedelta
from math import isfinite
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen
from xml.etree import ElementTree

import requests
from alfred_data import load_alfred
from catalog import CBR_RATE_SERIES, get_series, observation_available_at
from cbr_rates import RUONIA_URL, load_ruonia, load_table
from market_settings import market_settings
from steo_releases import NoSteoRelease

T_INVEST_API = "https://invest-public-api.tbank.ru/rest/tinkoff.public.invest.api.contract.v1."
T_INVEST_DAILY_MAX_DAYS = 6 * 365
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def load_series(series_id: str, start: date, end: date, *, as_of: date | None = None) -> list[tuple[date, float]]:
    """Возвращает пары (дата, значение) за период включительно, по возрастанию даты.

    Для месячных и квартальных наблюдений используется первый день периода.
    Для STEO и FRED версия выбирается на as_of, по умолчанию на конец периода.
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
    return [(day, value) for day, value, _ in load_observations(series_id, series, start, end)]


def load_observations(series_id, series, start, end):
    """Загружает тройки (дата, значение, доступно с) и проверяет ряд."""
    provider = series["provider"]
    try:
        if provider == "fred":
            params = series["params"]
            vintage = date.fromisoformat(params["vintage_date"])
            observations = load_alfred(params["fred_id"], start, end, vintage)
        elif provider == "cbr_rates":
            return load_cbr_rate_observations(start, end, (series_id,))[series_id]
        else:
            points = _load_points(series_id, series, start, end)
            observations = [(day, value, observation_available_at(series, day)) for day, value in points]
    except HTTPError as error:
        raise RuntimeError(f"Ошибка загрузки ряда {series_id!r} ({provider}): HTTP {error.code}.") from None

    seen = set()
    rows = []
    for day, value, known_on in observations:
        if not start <= day <= end:
            continue
        if day in seen:
            raise ValueError(f"В ряду {series_id!r} повторяется дата {day}.")
        if not isfinite(value):
            raise ValueError(f"В ряду {series_id!r} недопустимое значение за {day}.")
        seen.add(day)
        rows.append((day, value, known_on))
    return sorted(rows)


def load_cbr_rate_observations(start, end, series_ids=CBR_RATE_SERIES):
    groups = {}
    for series_id in series_ids:
        url, column = CBR_RATE_SERIES[series_id]
        groups.setdefault(url, {})[column] = series_id
    observations = {}
    for url, columns in groups.items():
        if url == RUONIA_URL:
            observations[columns["ruonia"]] = load_ruonia(start, end)
            continue
        # The provider sends the complete curve even for a single tenor request.
        table_columns = tuple(column for source, column in CBR_RATE_SERIES.values() if source == url)
        table = load_table(url, table_columns, start, end)
        for column, series_id in columns.items():
            spec = get_series(series_id)
            observations[series_id] = [(day, value, observation_available_at(spec, day))
                                       for day, value in table[column]]
    return observations


def _load_points(series_id, series, start, end):
    """Загружает значения, доступность которых определяется каталогом."""
    provider = series["provider"]
    if provider == "cbr":
        return _load_cbr(series, start, end)
    if provider == "eia_hormuz":
        return _load_hormuz(series)
    if provider == "eia_steo":
        return _load_steo(series)
    if provider == "tinvest":
        return _load_tinvest(series["params"], start, end)
    raise ValueError(f"У ряда {series_id!r} неизвестный поставщик {provider!r}.")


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
    settings = market_settings()
    token = settings.get("T_INVEST_TOKEN")
    if not token:
        raise ValueError("Укажите T_INVEST_TOKEN в корневом .env или в окружении.")

    verify = (
        settings.get("T_INVEST_CA_BUNDLE")
        or settings.get("REQUESTS_CA_BUNDLE")
        or settings.get("CURL_CA_BUNDLE")
        or settings.get("SSL_CERT_FILE")
        or True
    )
    instrument_id = f"{params['ticker']}_{params['class_code']}"
    prices = {}
    with requests.Session() as session:
        session.headers["Authorization"] = f"Bearer {token}"
        while start <= end:
            stop = min(start + timedelta(days=T_INVEST_DAILY_MAX_DAYS), end + timedelta(days=1))
            response = _invest_call(session, {
                "instrumentId": instrument_id,
                "interval": "CANDLE_INTERVAL_DAY",
                "from": f"{start}T00:00:00Z",
                "to": f"{stop}T00:00:00Z",
            }, verify)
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


def _invest_call(session, payload, verify):
    """Получает свечи и повторяет запрос один раз при временной ошибке."""
    label = f"Т-Инвестиции GetCandles ({payload['instrumentId']})"
    for attempt in range(2):
        try:
            with session.post(
                T_INVEST_API + "MarketDataService/GetCandles",
                json=payload,
                timeout=(4, 6),
                verify=verify,
                allow_redirects=False,
            ) as response:
                if response.status_code == 200:
                    return response.json()
                if attempt == 0 and response.status_code in {502, 503, 504}:
                    continue
                raise RuntimeError(f"{label}: HTTP {response.status_code}.")
        except requests.exceptions.SSLError:
            raise RuntimeError(f"{label}: не удалось проверить сертификат TLS.") from None
        except requests.exceptions.Timeout:
            if attempt:
                raise TimeoutError(f"{label}: таймаут после двух попыток.") from None
        except requests.exceptions.ConnectionError:
            if attempt:
                raise ConnectionError(f"{label}: не удалось подключиться после двух попыток.") from None
