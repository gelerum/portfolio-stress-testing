from datetime import date, timedelta


T_INVEST_CANDLES = "https://developer.tbank.ru/invest/api/market-data-service-get-candles"
EIA_STEO_FEB26 = "https://www.eia.gov/outlooks/steo/archives/feb26_base.xlsx"
EIA_STEO_NOV26 = "https://www.eia.gov/outlooks/steo/archives/nov26_base.xlsx"
STEO_PUBLISHED_AT = date(2026, 2, 10)
STEO_NOV26_PUBLISHED_AT = date(2026, 11, 10)

CATALOG = {
    "fred.brent_spot": {
        "provider": "fred",
        "source_url": "https://fred.stlouisfed.org/series/DCOILBRENTEU",
        "description": "Спотовая цена Brent FOB Europe",
        "unit": "USD/bbl",
        "frequency": "daily",
        "lag_days": 1,
        "params": {"fred_id": "DCOILBRENTEU"},
    },
    "eia.hormuz_oil_flow": {
        "provider": "eia_hormuz",
        "source_url": "https://www.eia.gov/todayinenergy/images/2025.06.16/fig1.xlsx",
        "description": "Среднесуточный поток нефти и нефтепродуктов через Ормузский пролив",
        "unit": "mb/d",
        "frequency": "quarterly",
        "published_at": date(2025, 6, 16),
        "params": {
            "sheet": "CrudeAndProducts",
            "series": "Total oil flows through Strait of Hormuz",
        },
    },
    "eia.steo.world_supply": {
        "provider": "eia_steo",
        "source_url": EIA_STEO_FEB26,
        "description": "Мировое производство нефти и других жидких топлив, исторические наблюдения",
        "unit": "mb/d",
        "frequency": "monthly",
        "published_at": STEO_PUBLISHED_AT,
        "params": {"edition": "feb26", "series": "papr_world"},
    },
    "eia.steo.world_consumption": {
        "provider": "eia_steo",
        "source_url": EIA_STEO_FEB26,
        "description": "Мировое потребление нефти и других жидких топлив, исторические наблюдения",
        "unit": "mb/d",
        "frequency": "monthly",
        "published_at": STEO_PUBLISHED_AT,
        "params": {"edition": "feb26", "series": "patc_world"},
    },
    "eia.steo.nov26.world_supply": {
        "provider": "eia_steo",
        "source_url": EIA_STEO_NOV26,
        "description": "Мировое производство нефти и других жидких топлив, выпуск для сравнения с фактом",
        "unit": "mb/d",
        "frequency": "monthly",
        "published_at": STEO_NOV26_PUBLISHED_AT,
        "params": {"edition": "nov26", "series": "papr_world"},
    },
    "eia.steo.nov26.world_consumption": {
        "provider": "eia_steo",
        "source_url": EIA_STEO_NOV26,
        "description": "Мировое потребление нефти и других жидких топлив, выпуск для сравнения с фактом",
        "unit": "mb/d",
        "frequency": "monthly",
        "published_at": STEO_NOV26_PUBLISHED_AT,
        "params": {"edition": "nov26", "series": "patc_world"},
    },
}

DEMO_TICKERS = (
    "SBER", "T", "NLMK", "SNGS", "GAZP", "SIBN", "LKOH", "TATN", "MTSS", "NVTK",
    "TRNFP", "YDEX", "SBMM",
)

for ticker in DEMO_TICKERS:
    CATALOG[f"moex.close.{ticker}"] = {
        "provider": "tinvest",
        "source_url": T_INVEST_CANDLES,
        "description": f"Цена закрытия {ticker} на Московской бирже",
        "unit": "RUB",
        "frequency": "session",
        "params": {
            "ticker": ticker,
            "class_code": "TQBR",
            "kind": "etf" if ticker == "SBMM" else "share",
        },
    }


def get_series(series_id: str) -> dict:
    """Возвращает описание ряда по его идентификатору в каталоге."""
    if series_id not in CATALOG:
        raise KeyError(f"Ряд {series_id!r} не зарегистрирован в Market Data.")
    return CATALOG[series_id]


def available_at(series_id: str, day: date) -> date:
    """Возвращает дату, с которой модель может использовать наблюдение."""
    series = get_series(series_id)
    published_at = series.get("published_at")
    if published_at is not None:
        return max(published_at, day)
    return day + timedelta(days=series.get("lag_days", 0))
