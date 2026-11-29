"""Чтение исходных и фактических рядов из снимков Market Data."""

from datetime import date


def _series_values(snapshot, series_id, unit):
    series = snapshot["series"].get(series_id)
    if series is None or not series["observations"]:
        raise ValueError(f"В снимке нет обязательного ряда {series_id!r}.")
    if series["unit"] != unit:
        raise ValueError(f"У ряда {series_id!r} в снимке должна быть единица {unit!r}.")

    as_of = date.fromisoformat(snapshot["as_of"])
    through = date.fromisoformat(snapshot["through"])
    prices = {}
    for observation in series["observations"]:
        day = date.fromisoformat(observation["date"])
        known_on = date.fromisoformat(observation["available_at"])
        if day > through or day > as_of or known_on > as_of:
            raise ValueError(f"В снимке ряда {series_id!r} есть наблюдение за пределами даты оценки.")
        if day in prices:
            raise ValueError(f"В снимке ряда {series_id!r} повторяется дата {day}.")
        prices[day] = observation["value"]
    return prices


def valuation_data(snapshot, tickers, start):
    """Возвращает исходные данные модели из снимка на дату оценки."""
    if snapshot["as_of"] != start.isoformat() or snapshot["through"] != start.isoformat():
        raise ValueError("Дата исходного снимка должна совпадать с датой оценки.")

    flow_id = "eia.hormuz_oil_flow"
    supply_id = "eia.steo.world_supply"
    demand_id = "eia.steo.world_consumption"
    flows = _series_values(snapshot, flow_id, "mb/d")
    supply = _series_values(snapshot, supply_id, "mb/d")
    demand = _series_values(snapshot, demand_id, "mb/d")
    quarter = max(flows)
    month = max(supply)
    if month != max(demand):
        raise ValueError("Последние месяцы производства и потребления в снимке должны совпадать.")

    flow_spec = snapshot["series"][flow_id]
    world_spec = snapshot["series"][supply_id]
    reference = {
        "hormuz_flow": flows[quarter],
        "hormuz_period": f"{quarter.year}-Q{(quarter.month - 1) // 3 + 1}",
        "hormuz_source": flow_spec["source_url"],
        "hormuz_published_at": flow_spec["published_at"],
        "world_supply": supply[month],
        "world_consumption": demand[month],
        "world_period": month.strftime("%Y-%m"),
        "world_source": world_spec["source_url"],
        "world_published_at": world_spec["published_at"],
    }
    histories = {ticker: _series_values(snapshot, f"moex.close.{ticker}", "RUB") for ticker in tickers}
    brent = _series_values(snapshot, "fred.brent_spot", "USD/bbl")
    return reference, histories, brent


def comparison_data(snapshot, tickers, end):
    """Возвращает фактические значения для сравнения с траекторией модели."""
    if snapshot is None:
        return {ticker: {} for ticker in tickers}, {}, {"papr_world": {}, "patc_world": {}}, None
    if date.fromisoformat(snapshot["through"]) < end:
        raise ValueError("Снимок для сравнения должен покрывать дату окончания сценария.")

    histories = {ticker: _series_values(snapshot, f"moex.close.{ticker}", "RUB") for ticker in tickers}
    brent = _series_values(snapshot, "fred.brent_spot", "USD/bbl")
    prefix = "eia.steo"
    if "eia.steo.world_supply" not in snapshot["series"]:
        prefix = "eia.steo.nov26"  # Имена в ранее сохранённых снимках сравнения.
    supply_id = f"{prefix}.world_supply"
    demand_id = f"{prefix}.world_consumption"
    oil = {}
    for code, series_id in (("papr_world", supply_id), ("patc_world", demand_id)):
        values = _series_values(snapshot, series_id, "mb/d")
        oil[code] = {day.year * 100 + day.month: value for day, value in values.items()}

    spec = snapshot["series"][supply_id]
    oil_source = {
        "source": spec["source_url"],
        "published_at": spec["published_at"],
        "frequency": "monthly",
        "series": {"production": "PAPR_WORLD", "consumption": "PATC_WORLD"},
        "unit": "million barrels per day",
    }
    return histories, brent, oil, oil_source
