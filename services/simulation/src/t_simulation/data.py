"""Load market observations and dated EIA reference data."""

import io
import json
import os
import ssl
from calendar import month_abbr
from datetime import date, timedelta
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from dotenv import dotenv_values, find_dotenv
from openpyxl import load_workbook
from catalog import get_series
from loaders import load_observations
from steo_releases import get_steo_release


API = "https://invest-public-api.tbank.ru/rest/tinkoff.public.invest.api.contract.v1."
HORMUZ_URL = "https://www.eia.gov/todayinenergy/images/2025.06.16/fig1.xlsx"
BRENT_SERIES = "fred.brent_spot"


class InvestData:
    def __init__(self):
        env_path = find_dotenv(usecwd=True)
        settings = {**(dotenv_values(env_path) if env_path else {}), **os.environ}
        self.token = settings.get("T_INVEST_TOKEN")
        if not self.token:
            raise ValueError("Укажите T_INVEST_TOKEN в .env.")
        verify = settings.get("T_INVEST_VERIFY", "true").lower()
        if verify not in {"true", "false"}:
            raise ValueError("T_INVEST_VERIFY должен быть true или false.")
        self.context = ssl.create_default_context()
        if verify == "false":
            self.context.check_hostname = False
            self.context.verify_mode = ssl.CERT_NONE

    def call(self, method, payload):
        request = Request(
            API + method,
            data=json.dumps(payload).encode(),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, context=self.context, timeout=20) as response:
                return json.load(response)
        except HTTPError as error:
            raise ValueError(f"T-Invest {method}: HTTP {error.code}") from None

    def instrument(self, ticker):
        method = "EtfBy" if ticker == "SBMM" else "ShareBy"
        response = self.call(f"InstrumentsService/{method}", {
            "idType": "INSTRUMENT_ID_TYPE_TICKER",
            "classCode": "TQBR",
            "id": ticker,
        })
        return response["instrument"]["uid"]

    def closes(self, uid, start, end):
        prices = {}
        while start <= end:
            stop = min(start + timedelta(days=180), end + timedelta(days=1))
            response = self.call("MarketDataService/GetCandles", {
                "instrumentId": uid,
                "interval": "CANDLE_INTERVAL_DAY",
                "from": f"{start}T00:00:00Z",
                "to": f"{stop}T00:00:00Z",
            })
            for row in response.get("candles", []):
                day = date.fromisoformat(row["time"][:10])
                if start <= day < stop and row.get("isComplete", True):
                    close = row["close"]
                    value = int(close.get("units", 0)) + close.get("nano", 0) / 1e9
                    if value > 0:
                        prices[day] = value
            start = stop
        return prices

    def brent_spot(self, start, end, *, as_of=None):
        """Загружает входы Brent на дату оценки и фактические значения для отчёта."""
        cutoff = end if as_of is None else as_of
        instruments = self.call("InstrumentsService/Indicatives", {})["instruments"]
        for instrument in instruments:
            label = f"{instrument.get('name', '')} {instrument.get('ticker', '')}".lower()
            if "brent" in label and "spot" in label and instrument.get("currency") == "usd":
                prices = self.closes(instrument["uid"], start, end)
                if prices and min(prices) <= start + timedelta(days=7):
                    if max(prices) >= end - timedelta(days=7):
                        source = f"T-Invest {instrument['ticker']}"
                        if as_of is None:
                            return prices, source
                        dated_prices = [
                            (day, value, day + timedelta(days=1))
                            for day, value in prices.items() if day < cutoff
                        ]
                        return dated_prices, prices, source
        # LCOc1 is a front-month futures indicator. The oil-price module uses spot.
        spec = get_series(BRENT_SERIES, as_of=cutoff)
        dated_prices = load_observations(BRENT_SERIES, spec, start, cutoff)
        if not dated_prices:
            raise ValueError("ALFRED не вернул доступную на дату оценки историю Brent spot.")
        source = "ALFRED DCOILBRENTEU"
        if as_of is None:
            return {day: value for day, value, _ in dated_prices}, source
        fact_spec = get_series(BRENT_SERIES, as_of=date.today())
        actual = load_observations(BRENT_SERIES, fact_spec, start, end)
        return dated_prices, {day: value for day, value, _ in actual}, source


def _workbook(url):
    with urlopen(url, timeout=20) as response:
        return load_workbook(io.BytesIO(response.read()), read_only=True, data_only=True)


def oil_reference(as_of):
    """Собирает нефтяные показатели из выпусков, доступных на дату оценки."""
    if as_of < date(2025, 6, 16):
        raise ValueError("Данные EIA об Ормузском проливе опубликованы 16 июня 2025 года.")
    release = get_steo_release(as_of)

    with_data = _workbook(HORMUZ_URL)
    try:
        rows = list(with_data["CrudeAndProducts"].values)
        flow_row = next(row for row in rows if row[1] == "Total oil flows through Strait of Hormuz")
        column = max(index for index, value in enumerate(flow_row) if isinstance(value, (int, float)))
        flow = flow_row[column]
        quarter = rows[2][column]
        period = f"20{quarter[2:]}-Q{quarter[0]}"
    finally:
        with_data.close()

    last_month, series = _steo_history(release["source_url"], ("papr_world", "patc_world"))
    year, month = divmod(last_month, 100)
    supply, demand = (series[key][last_month] for key in ("papr_world", "patc_world"))

    return {
        "hormuz_flow": flow,
        "hormuz_period": period,
        "hormuz_source": HORMUZ_URL,
        "hormuz_published_at": "2025-06-16",
        "world_supply": supply,
        "world_consumption": demand,
        "world_period": f"{year}-{month:02}",
        "world_source": release["source_url"],
        "world_published_at": release["published_at"].isoformat(),
    }


def _steo_history(url, series_ids):
    workbook = _workbook(url)
    try:
        table = list(workbook["3atab"].values)
        last_month = next(
            row[3] for row in workbook["Dates"].values
            if str(row[0]).startswith("Last Historical Month")
        )
        columns = {}
        for index, value in enumerate(table[2]):
            if isinstance(value, int) and 1900 <= value <= 2200 and table[3][index] == "Jan":
                for month in range(1, 13):
                    period = value * 100 + month
                    if period <= last_month and table[3][index + month - 1] == month_abbr[month]:
                        columns[period] = index + month - 1
        series = {}
        for key in series_ids:
            row = next(row for row in table if row[0] == key)
            series[key] = {period: row[index] for period, index in columns.items()
                           if isinstance(row[index], (int, float))}
        return last_month, series
    finally:
        workbook.close()


def historical_oil_balance(as_of=None):
    """Загружает фактическую историю из последнего выпуска на дату сравнения."""
    release = get_steo_release(as_of or date.today())
    _, series = _steo_history(release["source_url"], ("papr_world", "patc_world"))
    return series, {
        "source": release["source_url"],
        "published_at": release["published_at"].isoformat(),
        "frequency": "monthly",
        "series": {"production": "PAPR_WORLD", "consumption": "PATC_WORLD"},
        "unit": "million barrels per day",
    }
