"""Series catalog: what a series is, its unit and when an observation becomes known."""

from dataclasses import dataclass
from datetime import date, timedelta


@dataclass(frozen=True)
class Availability:
    """When the observation for `day` becomes known.

    lag_days: known at end of day + lag (FRED Brent: +1, CBR fixing: -1).
    published_at: fixed publication date for vintage data (EIA STEO edition).
    """
    lag_days: int = 0
    published_at: date | None = None

    def available_at(self, day: date) -> date:
        if self.published_at is not None:
            return max(self.published_at, day)
        return day + timedelta(days=self.lag_days)


@dataclass(frozen=True)
class SeriesSpec:
    id: str
    unit: str
    frequency: str          # "session" | "daily" | "monthly" | "quarterly"
    source: str             # provider key
    description: str
    availability: Availability = Availability()
    params: tuple = ()      # provider-specific, e.g. (("ticker", "LKOH"),)

    def param(self, key):
        return dict(self.params)[key]


def moex_close(ticker: str) -> SeriesSpec:
    kind = "etf" if ticker == "SBMM" else "share"
    return SeriesSpec(
        id=f"moex.close.{ticker}", unit="RUB", frequency="session", source="tinvest",
        description=f"Дневное закрытие {ticker} (TQBR), T-Invest GetCandles",
        params=(("ticker", ticker), ("kind", kind)),
    )


IMOEX = SeriesSpec("moex.index.IMOEX", "points", "session", "tinvest",
                   "Индекс МосБиржи, T-Invest Indicatives", params=(("ticker", "IMOEX"), ("kind", "indicative")))
BRENT = SeriesSpec("fred.brent_spot", "USD/bbl", "daily", "fred",
                   "Brent spot FOB Europe, FRED DCOILBRENTEU; дата без времени → известна на следующий день",
                   Availability(lag_days=1), params=(("fred_id", "DCOILBRENTEU"),))
USDRUB = SeriesSpec("cbr.usdrub", "RUB/USD", "daily", "cbr",
                    "Официальный курс ЦБ РФ (R01235); курс на дату d устанавливается накануне",
                    Availability(lag_days=-1), params=(("cbr_id", "R01235"),))
HORMUZ_FLOW = SeriesSpec("eia.hormuz_flow", "mb/d", "quarterly", "eia_hormuz",
                         "EIA: Total oil flows through Strait of Hormuz (Today in Energy 2025-06-16)",
                         Availability(published_at=date(2025, 6, 16)))
STEO_FEB26 = Availability(published_at=date(2026, 2, 10))
WORLD_SUPPLY = SeriesSpec("eia.steo.world_supply", "mb/d", "monthly", "eia_steo",
                          "EIA STEO feb26: PAPR_WORLD", STEO_FEB26,
                          params=(("edition", "feb26"), ("series", "papr_world")))
WORLD_CONSUMPTION = SeriesSpec("eia.steo.world_consumption", "mb/d", "monthly", "eia_steo",
                               "EIA STEO feb26: PATC_WORLD", STEO_FEB26,
                               params=(("edition", "feb26"), ("series", "patc_world")))


def default_catalog(tickers):
    return [*(moex_close(t) for t in tickers), IMOEX, BRENT, USDRUB,
            HORMUZ_FLOW, WORLD_SUPPLY, WORLD_CONSUMPTION]
