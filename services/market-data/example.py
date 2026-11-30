"""Пример загрузки рядов FRED, EIA и Т-Инвестиций."""

from argparse import ArgumentParser
from datetime import date

from catalog import get_series
from snapshots import NoDataAsOf, build_snapshot


def print_series(series_id: str, start: date, end: date) -> None:
    """Загружает один ряд и выводит значения с датами их доступности."""
    series = get_series(series_id)
    print(f"{series_id} — {series['description']}")
    try:
        snapshot = build_snapshot([series_id], start, end)
    except NoDataAsOf as error:
        print(error)
        return
    observations = snapshot["series"][series_id]["observations"]
    print(f"Дата наблюдения | Значение ({series['unit']}) | Доступно с")
    for row in observations:
        print(f"{row['date']} | {row['value']:.2f} | {row['available_at']}")
    print()


def main() -> None:
    """Показывает открытые ряды и при необходимости загружает котировки Сбера."""
    parser = ArgumentParser(description="Пример работы загрузчиков Market Data.")
    parser.add_argument("--tinvest", action="store_true", help="Загрузить также котировки Сбера. Нужен T_INVEST_TOKEN.")
    args = parser.parse_args()

    price_start = date(2026, 2, 20)
    price_end = date(2026, 2, 25)
    steo_start = date(2025, 11, 1)
    steo_end = date(2026, 2, 24)

    print_series("fred.brent_spot", price_start, price_end)
    print_series("eia.hormuz_oil_flow", date(2024, 1, 1), date(2025, 6, 16))
    print_series("eia.steo.world_supply", steo_start, steo_end)
    print_series("eia.steo.world_consumption", steo_start, steo_end)
    if args.tinvest:
        print_series("moex.close.SBER", price_start, price_end)


if __name__ == "__main__":
    main()
