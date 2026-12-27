from datetime import date, timedelta

from alfred_data import ALFRED_URL, load_alfred
from cbr_rates import CURVE_TENORS, KEY_RATE_URL, OFZ_CURVE_URL, RUONIA_URL
from gpr_data import GPR_CATALOG
from public_context import PUBLIC_CONTEXT
from steo_releases import ARCHIVE_URL, get_steo_release

T_INVEST_CANDLES = "https://developer.tbank.ru/invest/api/market-data-service-get-candles"

# Operator-imported, dated educational inputs. Never downloaded by the provider refresh job.
ISSUER_CREDIT_ARCHIVE = {
    "pilot.moex.smlt_close": {
        "provider": "pinned_pilot", "unit": "RUB", "frequency": "daily", "params": {},
        "description": "Архивная отметка акции SMLT для учебного стресса",
        "source_url": "https://iss.moex.com/iss/history/engines/stock/markets/shares/boards/TQBR/securities/SMLT.json",
    },
    "pilot.moex.p13_calibrated_ytm": {
        "provider": "pinned_pilot", "unit": "pct", "frequency": "daily", "params": {},
        "description": "Модельная полная доходность БО-П13, откалиброванная к грязной отметке",
        "source_url": "https://iss.moex.com/iss/history/engines/stock/markets/bonds/boards/TQCB/securities/RU000A107RZ0.json",
    },
}

CATALOG = {
    **ISSUER_CREDIT_ARCHIVE,
    **PUBLIC_CONTEXT,
    **GPR_CATALOG,
    "cbr.usd_rub": {
        "provider": "cbr",
        "source_url": "https://www.cbr.ru/scripts/XML_dynamic.asp",
        "description": "Официальный курс Банка России, рублей за 1 доллар США, по датам вступления в силу с 1998 года",
        "unit": "RUB/USD",
        "frequency": "on_rate_setting",
        "params": {"currency_id": "R01235", "first_date": "1998-01-01"},
    },
    "fred.brent_spot": {
        "provider": "fred",
        "source_url": ALFRED_URL + "?seid=DCOILBRENTEU",
        "description": "Спотовая цена Brent FOB Europe",
        "unit": "USD/bbl",
        "frequency": "daily",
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
        "source_url": ARCHIVE_URL,
        "description": "Мировое производство нефти и других жидких топлив, исторические наблюдения",
        "unit": "mb/d",
        "frequency": "monthly",
        "params": {"series": "papr_world"},
    },
    "eia.steo.world_consumption": {
        "provider": "eia_steo",
        "source_url": ARCHIVE_URL,
        "description": "Мировое потребление нефти и других жидких топлив, исторические наблюдения",
        "unit": "mb/d",
        "frequency": "monthly",
        "params": {"series": "patc_world"},
    },
}

CBR_RATE_SERIES = {"cbr.key_rate": (KEY_RATE_URL, "key_rate"), "cbr.ruonia": (RUONIA_URL, "ruonia")}
CBR_RATE_SERIES.update({f"cbr.ofz_zcyc.{tenor}": (OFZ_CURVE_URL, tenor) for tenor in CURVE_TENORS})
for series_id, (url, column) in CBR_RATE_SERIES.items():
    description = {"key_rate": "Действующая ключевая ставка Банка России",
                   "ruonia": "Индикатор однодневной ставки RUONIA"}.get(column)
    CATALOG[series_id] = {
        "provider": "cbr_rates",
        "source_url": url,
        "description": description or f"Бескупонная доходность ОФЗ, срок {column}",
        "unit": "pct",
        "frequency": "official_observation",
        "params": {
            "column": column,
            "unit_description": "percent per annum",
            "availability": ("source_publication_date" if column == "ruonia"
                             else "observation_date_assumed_publication_date"),
            "vintages": "not_provided",
        },
    }

# Старые запросы с явным выпуском продолжают ссылаться именно на него.
for name in ("world_supply", "world_consumption"):
    spec = CATALOG[f"eia.steo.{name}"]
    CATALOG[f"eia.steo.nov26.{name}"] = {**spec, "params": {**spec["params"], "edition": "nov26"}}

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


def get_series(series_id: str, *, as_of: date | None = None) -> dict:
    """Возвращает описание ряда. Для STEO с датой оценки выбирает конкретный файл."""
    if series_id not in CATALOG:
        raise KeyError(f"Ряд {series_id!r} не зарегистрирован в Market Data.")
    spec = CATALOG[series_id]
    if spec["provider"] == "fred" and as_of is not None:
        return {**spec, "params": {**spec["params"], "vintage_date": as_of.isoformat()}}
    if spec["provider"] != "eia_steo" or as_of is None:
        return spec
    edition = spec["params"].get("edition")
    release = get_steo_release(date.max if edition else as_of, edition=edition)
    return {
        **spec,
        "published_at": release["published_at"],
        "source_url": release["source_url"],
        "params": {**spec["params"], "edition": release["edition"]},
    }


def available_at(series_id: str, day: date, *, as_of: date | None = None) -> date:
    """Возвращает дату доступности. Для плавающего выпуска STEO передайте дату оценки."""
    if series_id in PUBLIC_CONTEXT or series_id in GPR_CATALOG:
        raise ValueError("Дату доступности этого ряда читайте из локального архива Market Data.")
    series = get_series(series_id, as_of=as_of)
    if series["provider"] == "fred":
        points = load_alfred(series["params"]["fred_id"], day, day, as_of or date.today())
        if not points:
            raise ValueError(f"Нет опубликованного наблюдения ряда {series_id!r} за {day}.")
        return points[0][2]
    if series["provider"] == "eia_steo" and as_of is None:
        if "edition" not in series["params"]:
            raise ValueError("Для даты доступности наблюдения STEO укажите as_of.")
        series = get_series(series_id, as_of=date.max)
    return observation_available_at(series, day)


def observation_available_at(series: dict, day: date) -> date:
    """Вычисляет доступность наблюдения по описанию уже выбранного источника."""
    published_at = series.get("published_at")
    if published_at is not None:
        return max(published_at, day)
    return day + timedelta(days=series.get("lag_days", 0))
