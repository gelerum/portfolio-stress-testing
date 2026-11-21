"""Save simulation traces and charts with historical comparison lines."""

import csv
from datetime import date
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.pyplot as plt


def _write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def _plot(path, title, unit, lines, shock):
    figure, axes = plt.subplots(figsize=(9, 4.4), layout="constrained")
    for label, rows, key, style in lines:
        points = [(date.fromisoformat(row["date"]), row[key]) for row in rows if row[key] is not None]
        if points:
            days, values = zip(*points)
            axes.plot(days, values, label=label, **style)
    axes.axvline(shock, color="0.45", linestyle=":", label="28 февраля: шок" if shock.month == 2 and shock.day == 28 else "Дата шока")
    axes.set(title=title, ylabel=unit)
    axes.xaxis.set_major_locator(mdates.DayLocator(interval=3))
    axes.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m"))
    axes.grid(axis="y", alpha=0.25)
    axes.legend()
    figure.savefig(path, dpi=130)
    plt.close(figure)


def _comparison(base, stress, modeled, actual):
    return [
        ("Базовый сценарий", base, modeled, {"color": "#386cb0"}),
        ("Стресс-сценарий", stress, modeled, {"color": "#d95f02"}),
        ("Факт", base, actual, {"color": "#16836a", "marker": ".", "linestyle": "--"}),
    ]


def write_report(daily_rows, position_rows, metadata, shock, started_at):
    destination = Path("runs")
    destination.mkdir(exist_ok=True)
    timestamp = started_at.strftime("%Y-%m-%d_%H-%M-%S")
    output = destination / timestamp
    try:
        output.mkdir()
    except FileExistsError:
        output = destination / f"{timestamp}.{started_at.microsecond:06d}"
        output.mkdir()
    _write_csv(output / "daily.csv", daily_rows)
    _write_csv(output / "positions.csv", position_rows)
    (output / "run.json").write_text(
        json.dumps({**metadata, "started_at": started_at.isoformat()}, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )

    charts = output / "charts"
    chart_positions = charts / "positions"
    chart_positions.mkdir(parents=True)
    base = [row for row in daily_rows if row["branch"] == "base"]
    stress = [row for row in daily_rows if row["branch"] == "stress"]
    _plot(charts / "portfolio.png", "Стоимость портфеля", "₽",
          _comparison(base, stress, "portfolio_rub", "actual_portfolio_rub"), shock)
    _plot(charts / "brent.png", "Brent", "USD за баррель",
          _comparison(base, stress, "brent_usd", "actual_brent_usd"), shock)
    _plot(charts / "oil_balance.png", "Нефтяной баланс · факт по месяцам", "млн баррелей в сутки", [
        ("Предложение · база", base, "available_oil_supply", {"color": "#386cb0", "linestyle": ":"}),
        ("Предложение · стресс", stress, "available_oil_supply", {"color": "#386cb0"}),
        ("Предложение · факт (производство)", base,
         "actual_world_production_monthly",
         {"color": "#16836a", "linestyle": "--", "drawstyle": "steps-post"}),
        ("Спрос · база", base, "modeled_oil_demand", {"color": "#d95f02", "linestyle": ":"}),
        ("Спрос · стресс", stress, "modeled_oil_demand", {"color": "#d95f02"}),
        ("Спрос · факт (потребление)", base, "actual_world_consumption_monthly",
         {"color": "#7b3294", "linestyle": "--", "drawstyle": "steps-post"}),
    ], shock)
    for ticker in metadata["calibration"]:
        base_prices = [row for row in position_rows if row["ticker"] == ticker and row["branch"] == "base"]
        stress_prices = [row for row in position_rows if row["ticker"] == ticker and row["branch"] == "stress"]
        _plot(chart_positions / f"{ticker}.png", f"{ticker} · цена бумаги", "₽ за бумагу",
              _comparison(base_prices, stress_prices, "price_rub", "actual_price_rub"), shock)
    return output
