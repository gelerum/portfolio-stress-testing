"""Keyless dated releases for market and energy stress-test context."""

import csv
import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from math import isfinite
from tempfile import SpooledTemporaryFile
from urllib.parse import urlencode
from urllib.request import urlopen
from zipfile import ZipFile

ALFRED_GRAPH = "https://alfred.stlouisfed.org/graph/alfredgraph.csv"
EIA_INTL = "https://api.eia.gov/bulk/INTL.zip"
EUROSTAT = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/nrg_ti_oilm"

PUBLIC_CONTEXT = {}
for name, code, unit, frequency, description in (
    ("vix", "VIXCLS", "index", "daily", "Индекс ожидаемой волатильности S&P 500 (VIX)"),
    ("oil_volatility", "OVXCLS", "index", "daily", "Индекс ожидаемой волатильности нефти (OVX)"),
    ("gold_volatility", "GVZCLS", "index", "daily", "Индекс ожидаемой волатильности золота (GVZ)"),
    ("nasdaq_composite", "NASDAQCOM", "index", "daily", "Индекс Nasdaq Composite"),
    ("us_high_yield_spread", "BAMLH0A0HYM2", "pct", "daily", "Спред высокодоходных облигаций США, п.п."),
    ("us_treasury_2y", "DGS2", "pct", "daily", "Доходность казначейских бумаг США, 2 года, % годовых"),
    ("us_treasury_10y", "DGS10", "pct", "daily", "Доходность казначейских бумаг США, 10 лет, % годовых"),
    ("fed_funds_effective", "DFF", "pct", "daily", "Эффективная ставка Fed Funds, % годовых"),
    ("usd_broad", "DTWEXBGS", "index", "daily", "Широкий номинальный индекс доллара США"),
    ("eur_usd", "DEXUSEU", "USD/EUR", "daily", "Доллары США за евро"),
    ("usd_cny", "DEXCHUS", "CNY/USD", "daily", "Китайские юани за доллар США"),
    ("wti_spot", "DCOILWTICO", "USD/bbl", "daily", "Спотовая цена нефти WTI в Кушинге"),
    ("henry_hub", "MHHNGSP", "USD/MMBtu", "monthly", "Месячная спотовая цена газа Henry Hub"),
    ("us_regular_gasoline", "GASREGW", "USD/gal_us", "weekly", "Розничная цена обычного бензина в США"),
    ("copper", "PCOPPUSDM", "USD/t", "monthly", "Мировая цена меди, долл. за метрическую тонну"),
    ("wheat", "PWHEAMTUSDM", "USD/t", "monthly", "Мировая цена пшеницы, долл. за метрическую тонну"),
    ("us_cpi", "CPIAUCSL", "index", "monthly", "ИПЦ США, сезонно скорректированный"),
    ("us_energy_cpi", "CPIENGSL", "index", "monthly", "ИПЦ США: энергия, сезонно скорректированный"),
    ("us_unemployment", "UNRATE", "pct", "monthly", "Безработица США, сезонно скорректированная"),
    ("us_industrial_production", "INDPRO", "index", "monthly", "Промышленное производство США, индекс"),
    ("us_treasury_1m", "DGS1MO", "pct", "daily", "Доходность казначейских бумаг США, 1 месяц, % годовых"),
    ("us_treasury_3m", "DGS3MO", "pct", "daily", "Доходность казначейских бумаг США, 3 месяца, % годовых"),
    ("us_treasury_30y", "DGS30", "pct", "daily", "Доходность казначейских бумаг США, 30 лет, % годовых"),
    ("us_breakeven_5y", "T5YIE", "pct", "daily", "Рыночная безубыточная инфляция США, 5 лет"),
    ("us_breakeven_10y", "T10YIE", "pct", "daily", "Рыночная безубыточная инфляция США, 10 лет"),
    ("us_real_treasury_10y", "DFII10", "pct", "daily", "Реальная доходность TIPS США, 10 лет, % годовых"),
    ("sofr", "SOFR", "pct", "daily", "Обеспеченная ставка овернайт в долларах США (SOFR), % годовых"),
    ("us_mortgage_30y", "MORTGAGE30US", "pct", "weekly", "Ставка по 30-летней ипотеке США, % годовых"),
    ("us_investment_grade_spread", "BAMLC0A0CM", "pct", "daily", "Спред корпоративных облигаций США инвесткласса, п.п."),
    ("us_bb_spread", "BAMLH0A1HYBB", "pct", "daily", "Спред корпоративных облигаций США рейтинга BB, п.п."),
    ("us_ccc_and_lower_spread", "BAMLH0A3HYC", "pct", "daily", "Спред облигаций США рейтинга CCC и ниже, п.п."),
    ("usd_jpy", "DEXJPUS", "JPY/USD", "daily", "Японские иены за доллар США"),
    ("gbp_usd", "DEXUSUK", "USD/GBP", "daily", "Доллары США за фунт стерлингов"),
    ("usd_cad", "DEXCAUS", "CAD/USD", "daily", "Канадские доллары за доллар США"),
    ("usd_krw", "DEXKOUS", "KRW/USD", "daily", "Южнокорейские воны за доллар США"),
    ("usd_mxn", "DEXMXUS", "MXN/USD", "daily", "Мексиканские песо за доллар США"),
    ("usd_inr", "DEXINUS", "INR/USD", "daily", "Индийские рупии за доллар США"),
    ("usd_brl", "DEXBZUS", "BRL/USD", "daily", "Бразильские реалы за доллар США"),
    ("usd_chf", "DEXSZUS", "CHF/USD", "daily", "Швейцарские франки за доллар США"),
    ("us_pce_price_index", "PCEPI", "index", "monthly", "Дефлятор личного потребления США, сезонно скорректированный"),
    ("us_core_cpi", "CPILFESL", "index", "monthly", "ИПЦ США без еды и энергии, сезонно скорректированный"),
    ("us_nonfarm_payrolls", "PAYEMS", "thousand_jobs", "monthly", "Рабочие места вне сельского хозяйства США"),
    ("us_initial_jobless_claims", "ICSA", "claims", "weekly", "Первичные заявки на пособие в США"),
    ("us_housing_starts", "HOUST", "thousand_units/year", "monthly", "Начатые жилые объекты США, годовой темп с сезонной корректировкой"),
    ("us_retail_and_food_sales", "RSAFS", "million_USD", "monthly", "Розница и общепит США, сезонно скорректированные продажи"),
    ("us_consumer_sentiment", "UMCSENT", "index", "monthly", "Индекс потребительских настроений Мичиганского университета"),
    ("us_real_gdp", "GDPC1", "billion_USD_2017/year", "quarterly", "Реальный ВВП США, годовой темп, цепные доллары 2017 года"),
    ("us_producer_prices", "PPIACO", "index", "monthly", "Индекс цен производителей США по всем товарным группам"),
    ("aluminum", "PALUMUSDM", "USD/t", "monthly", "Мировая цена алюминия, долл. за метрическую тонну"),
    ("nickel", "PNICKUSDM", "USD/t", "monthly", "Мировая цена никеля, долл. за метрическую тонну"),
    ("zinc", "PZINCUSDM", "USD/t", "monthly", "Мировая цена цинка, долл. за метрическую тонну"),
    ("australian_coal", "PCOALAUUSDM", "USD/t", "monthly", "Австралийский уголь, долл. за метрическую тонну"),
    ("soybeans", "PSOYBUSDM", "USD/t", "monthly", "Мировая цена соевых бобов, долл. за метрическую тонну"),
    ("maize", "PMAIZMTUSDM", "USD/t", "monthly", "Мировая цена кукурузы, долл. за метрическую тонну"),
    ("eu_natural_gas", "PNGASEUUSDM", "USD/MMBtu", "monthly", "Европейский ориентир цены природного газа"),
    ("japan_lng", "PNGASJPUSDM", "USD/MMBtu", "monthly", "Японский ориентир цены импортного СПГ"),
    ("us_diesel_retail", "GASDESW", "USD/gal_us", "weekly", "Розничная цена автомобильного дизеля в США"),
    ("ny_heating_oil_spot", "DHOILNYH", "USD/gal_us", "daily", "Спотовая цена печного топлива в гавани Нью-Йорка"),
):
    PUBLIC_CONTEXT[f"alfred.{name}"] = {
        "provider": "alfred_vintage", "source_url": ALFRED_GRAPH + "?id=" + code,
        "description": description, "unit": unit, "frequency": frequency,
        "params": {"fred_id": code, "availability": "selected_vintage_date"},
    }

COUNTRIES = {
    "world": ("WORL", "мир"), "russia": ("RUS", "Россия"), "us": ("USA", "США"),
    "china": ("CHN", "Китай"), "saudi_arabia": ("SAU", "Саудовская Аравия"),
    "iran": ("IRN", "Иран"), "iraq": ("IRQ", "Ирак"), "uae": ("ARE", "ОАЭ"), "canada": ("CAN", "Канада"),
    "brazil": ("BRA", "Бразилия"), "mexico": ("MEX", "Мексика"), "norway": ("NOR", "Норвегия"),
    "kazakhstan": ("KAZ", "Казахстан"), "kuwait": ("KWT", "Кувейт"), "nigeria": ("NGA", "Нигерия"),
}
for name, (code, country) in COUNTRIES.items():
    for suffix, source_id, source_unit, unit, scale, frequency, description in (
        ("crude_production", f"57-1-{code}-TBPD.M", "thousand barrels per day", "mb/d", 0.001,
         "monthly", "Добыча сырой нефти с промысловым конденсатом"),
        ("dry_gas_production", f"26-1-{code}-BCF.A", "billion cubic feet", "bcf", 1,
         "annual", "Добыча сухого природного газа"),
        ("coal_production", f"7-1-{code}-TST.A", "thousand short tons", "thousand_short_ton", 1,
         "annual", "Добыча угля"),
    ):
        if frequency == "annual" and name not in {"world", "russia", "us", "china"}:
            continue
        PUBLIC_CONTEXT[f"eia.intl.{name}.{suffix}"] = {
            "provider": "eia_intl_bulk", "source_url": EIA_INTL, "description": f"{description}: {country}",
            "unit": unit, "frequency": frequency,
            "params": {"series_id": "INTL." + source_id, "source_unit": source_unit,
                       "scale": scale, "availability": "series_last_updated"},
        }

# Comparable gas balances and power mixes, plus demand in four other major economies.
PRIMARY_ENERGY_MARKETS = {name: COUNTRIES[name] for name in ("world", "russia", "us", "china")}
OTHER_ENERGY_MARKETS = {
    "germany": ("DEU", "Германия"), "india": ("IND", "Индия"),
    "japan": ("JPN", "Япония"), "uk": ("GBR", "Великобритания"),
}
for suffix, activity, source_unit, unit, description, markets in (
    ("dry_gas_consumption", "26-2", "BCF", "bcf", "Потребление сухого природного газа",
     PRIMARY_ENERGY_MARKETS | OTHER_ENERGY_MARKETS),
    ("dry_gas_imports", "26-3", "BCF", "bcf", "Импорт сухого природного газа", PRIMARY_ENERGY_MARKETS),
    ("dry_gas_exports", "26-4", "BCF", "bcf", "Экспорт сухого природного газа", PRIMARY_ENERGY_MARKETS),
    ("electricity_generation", "2-12", "BKWH", "TWh", "Чистая выработка электроэнергии",
     PRIMARY_ENERGY_MARKETS | OTHER_ENERGY_MARKETS),
    ("nuclear_generation", "27-12", "BKWH", "TWh", "Выработка АЭС", PRIMARY_ENERGY_MARKETS),
    ("hydro_generation", "33-12", "BKWH", "TWh", "Выработка ГЭС", PRIMARY_ENERGY_MARKETS),
    ("solar_generation", "116-12", "BKWH", "TWh", "Солнечная выработка", PRIMARY_ENERGY_MARKETS),
    ("wind_generation", "37-12", "BKWH", "TWh", "Ветровая выработка", PRIMARY_ENERGY_MARKETS),
    ("coal_consumption", "7-2", "TST", "thousand_short_ton", "Потребление угля", OTHER_ENERGY_MARKETS),
):
    raw_units = {"BCF": "billion cubic feet", "BKWH": "billion kilowatthours", "TST": "thousand short tons"}
    for name, (code, country) in markets.items():
        PUBLIC_CONTEXT[f"eia.intl.{name}.{suffix}"] = {
            "provider": "eia_intl_bulk", "source_url": EIA_INTL, "description": f"{description}: {country}",
            "unit": unit, "frequency": "annual",
            "params": {"series_id": f"INTL.{activity}-{code}-{source_unit}.A", "source_unit": raw_units[source_unit],
                       "scale": 1, "availability": "series_last_updated"},
        }

EUROSTAT_AXES = ("freq", "geo", "partner", "siec", "unit")
EUROSTAT_OIL_PARTNERS = (
    ("russia", "RU", "из России"), ("total", "TOTAL", "все поставщики"),
    ("us", "US", "из США"), ("norway", "NO", "из Норвегии"), ("kazakhstan", "KZ", "из Казахстана"),
    ("saudi_arabia", "SA", "из Саудовской Аравии"), ("iraq", "IQ", "из Ирака"), ("libya", "LY", "из Ливии"),
)
for name, product, description in (
    ("crude", "O4100_TOT", "сырая нефть"), ("products", "O4600", "нефтепродукты"),
):
    for area, partner, origin in EUROSTAT_OIL_PARTNERS:
        dimensions = {"freq": "M", "geo": "EU27_2020", "partner": partner, "siec": product, "unit": "THS_T"}
        PUBLIC_CONTEXT[f"eurostat.eu27.{name}_imports.{area}"] = {
            "provider": "eurostat", "source_url": EUROSTAT + "?" + urlencode(dimensions),
            "description": f"Импорт ЕС-27 ({origin}): {description}", "unit": "thousand_t", "frequency": "monthly",
            "params": {**dimensions, "availability": "dataset_updated"},
        }


def _rows(points, start, cutoff, published):
    if published > cutoff:
        raise ValueError(f"Выпуск от {published} новее среза архива {cutoff}.")
    seen = {}
    for day, value in points:
        if not start <= day <= cutoff:
            continue
        if day > published or day in seen or not isfinite(value):
            raise ValueError(f"Некорректное наблюдение за {day} в выпуске от {published}.")
        seen[day] = value
    if not seen:
        raise ValueError("В выпуске нет наблюдений за период архива.")
    return [[day.isoformat(), seen[day], published.isoformat(), None] for day in sorted(seen)]


def _alfred(text, code, vintage):
    reader = csv.reader(io.StringIO(text))
    if next(reader, None) != ["observation_date", f"{code}_{vintage:%Y%m%d}"]:
        raise ValueError(f"ALFRED не подтвердил ряд {code} и винтаж {vintage}.")
    return [(date.fromisoformat(day), float(value)) for day, value in reader if value not in {"", "."}]


def _utc_day(timestamp):
    value = datetime.fromisoformat(timestamp)
    if value.tzinfo is None:
        raise ValueError("У времени обновления источника нет часового пояса.")
    return value.astimezone(UTC).date()


def _eurostat(payload, dimensions):
    axes, sizes, dims = payload["id"], payload["size"], payload["dimension"]
    if (payload["source"] != "ESTAT" or len(axes) != len(sizes) or len(axes) != len(dimensions) + 1
            or set(axes) != {*dimensions, "time"}):
        raise ValueError("Неожиданные измерения Eurostat.")
    for axis, key in dimensions.items():
        if sizes[axes.index(axis)] != 1 or dims[axis]["category"]["index"] != {key: 0}:
            raise ValueError(f"Eurostat не подтвердил фильтр {axis}={key}.")
    time_indices = dims["time"]["category"]["index"]
    time_size = sizes[axes.index("time")]
    if len(time_indices) != time_size or set(time_indices.values()) != set(range(time_size)):
        raise ValueError("Неожиданная ось времени Eurostat.")
    values = payload["value"]
    if not set(values) <= {str(position) for position in time_indices.values()}:
        raise ValueError("Неизвестный индекс наблюдения Eurostat.")
    points = [(date.fromisoformat(period + "-01"), float(values[str(position)]))
              for period, position in time_indices.items() if str(position) in values]
    return _utc_day(payload["updated"]), points


def _eia_series(archive, wanted):
    found = {}
    with ZipFile(archive) as zipped:
        member = zipped.getinfo("INTL.txt")
        if member.file_size > 250 * 1024 * 1024:
            raise ValueError("Распакованный архив EIA превышает лимит.")
        with zipped.open(member) as records:
            for line in records:
                item = json.loads(line)
                code = item.get("series_id")
                if code not in wanted:
                    continue
                if code in found or item["units"] != wanted[code]["source_unit"]:
                    raise ValueError(f"Дубликат или неверная единица EIA: {code}.")
                pattern = "%Y%m" if code.endswith(".M") else "%Y"
                points = [(datetime.strptime(period, pattern).date(), float(value) * wanted[code]["scale"])
                          for period, value in item["data"] if value not in {None, "NA", "--"}]
                found[code] = (item["last_updated"], points)
    if missing := wanted.keys() - found.keys():
        raise ValueError(f"В архиве EIA отсутствуют ряды: {', '.join(sorted(missing))}.")
    return found


def _download(url):
    with urlopen(url, timeout=30) as response:
        content = response.read(2 * 1024 * 1024 + 1)
    if len(content) > 2 * 1024 * 1024:
        raise ValueError("Ответ публичного источника превышает лимит.")
    return content


def _download_eia(wanted):
    with SpooledTemporaryFile(max_size=2 * 1024 * 1024) as archive, urlopen(EIA_INTL, timeout=60) as response:
        while chunk := response.read(1024 * 1024):
            archive.write(chunk)
            if archive.tell() > 64 * 1024 * 1024:
                raise ValueError("Архив EIA превышает лимит.")
        return _eia_series(archive, wanted)


def load_public_context(start, cutoff, *, series_ids=None):
    """Return one dated version per requested series; never infer historical publication dates."""
    specs = PUBLIC_CONTEXT if series_ids is None else {key: PUBLIC_CONTEXT[key] for key in series_ids}
    wanted = {spec["params"]["series_id"]: spec["params"] for spec in specs.values()
              if spec["provider"] == "eia_intl_bulk"}
    eia = _download_eia(wanted) if wanted else {}

    def load(series_id):
        spec = specs[series_id]
        provider, url, params = (spec[k] for k in ("provider", "source_url", "params"))
        try:
            if provider == "alfred_vintage":
                url += "&" + urlencode({"ALFREDGraph": 1, "cosd": start, "coed": cutoff, "vintage_date": cutoff})
                points = _alfred(_download(url).decode("utf-8-sig"), params["fred_id"], cutoff)
                published = cutoff
            elif provider == "eurostat":
                url += "&" + urlencode({"sinceTimePeriod": start.strftime("%Y-%m"), "lang": "en"})
                dimensions = {axis: params[axis] for axis in EUROSTAT_AXES}
                published, points = _eurostat(json.loads(_download(url)), dimensions)
            else:
                updated, points = eia[params["series_id"]]
                published = _utc_day(updated)
            return series_id, ({**spec, "source_url": url, "published_at": published},
                               _rows(points, start, cutoff, published))
        except (OSError, ValueError, KeyError) as error:
            raise ValueError(f"{series_id}: {error}") from error

    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(pool.map(load, specs))
