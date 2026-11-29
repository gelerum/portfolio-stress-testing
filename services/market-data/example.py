"""Пример загрузки рядов FRED, EIA и Т-Инвестиций."""

from argparse import ArgumentParser
from datetime import date

from catalog import available_at, get_series
from loaders import load_series


def print_series(series_id: str, start: date, end: date) -> None:
    """Загружает один ряд и выводит значения с датами их доступности."""
    series = get_series(series_id)
    observations = load_series(series_id, start, end)

    print(f"{series_id} — {series['description']}")
    print(f"Дата наблюдения | Значение ({series['unit']}) | Доступно с")
    for day, value in observations:
        available_day = available_at(series_id, day, as_of=end)
        print(f"{day} | {value:.2f} | {available_day}")
    print()


def main() -> None:
    """Показывает открытые ряды и при необходимости загружает котировки Сбера."""
    parser = ArgumentParser(description="Пример работы загрузчиков Market Data.")
    parser.add_argument("--tinvest", action="store_true", help="Загрузить также котировки Сбера. Нужен T_INVEST_TOKEN.")
    args = parser.parse_args()

    price_start = date(2026, 2, 20)
    price_end = date(2026, 2, 25)
    steo_start = date(2025, 11, 1)
    steo_end = date(2026, 2, 1)

    print_series("fred.brent_spot", price_start, price_end)
    print_series("eia.hormuz_oil_flow", date(2024, 1, 1), date(2025, 4, 1))
    print_series("eia.steo.world_supply", steo_start, steo_end)
    print_series("eia.steo.world_consumption", steo_start, steo_end)
    if args.tinvest:
        print_series("moex.close.SBER", price_start, price_end)


if __name__ == "__main__":
    main()
