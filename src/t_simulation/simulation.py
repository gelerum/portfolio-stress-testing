"""Run the MVP oil shock on the base and stress portfolio paths."""

from datetime import date, timedelta

from . import asset_response, oil_demand, oil_price, oil_supply, portfolio
from .data import InvestData, historical_oil_production, oil_reference
from .report import write_report


HISTORY_START = date(2024, 1, 1)


def simulate(request):
    start = date.fromisoformat(request["start_date"])
    end = date.fromisoformat(request["end_date"])
    acquired = date.fromisoformat(request["portfolio_acquired_on"])
    parameters = request["parameters"]
    shock = date.fromisoformat(parameters["shock_start_date"])
    elasticity = float(parameters["oil_demand_elasticity"])
    positions = request["portfolio"]
    tickers = [position["ticker"] for position in positions]
    if not HISTORY_START < acquired <= start < shock <= end:
        raise ValueError("Проверьте даты покупки, оценки, сценария и окончания.")
    if not tickers or len(tickers) != len(set(tickers)):
        raise ValueError("Портфель должен содержать уникальные тикеры.")
    if (
        parameters["mode"] != "stress_test" or parameters["event"] != "full_closure"
        or parameters["supply_flow_series"] != "eia.hormuz_oil_flow"
    ):
        raise ValueError("MVP поддерживает стресс-тест полного перекрытия Ормуза.")
    if not 0 < elasticity < float("inf"):
        raise ValueError("Эластичность спроса должна быть положительной и конечной.")

    reference = oil_reference(start)
    actual_production, production_source = historical_oil_production()
    invest = InvestData()
    histories = {
        ticker: invest.closes(invest.instrument(ticker), HISTORY_START, end)
        for ticker in tickers
    }
    brent, brent_source = invest.brent_spot(HISTORY_START, end)
    market_days = {ticker: sorted(histories[ticker]) for ticker in tickers}
    brent_days = sorted(brent)
    calibration = {
        ticker: asset_response.calibrate(histories[ticker], brent, start, ticker)
        for ticker in tickers
    }
    starting_prices = {
        ticker: asset_response.last_close(histories[ticker], market_days[ticker], start)
        for ticker in tickers
    }
    purchase_prices = {
        ticker: asset_response.last_close(histories[ticker], market_days[ticker], acquired)
        for ticker in tickers
    }
    # Date-only Brent data is treated as available on the following day.
    base_brent = asset_response.last_close(brent, brent_days, start, same_day=False)
    if base_brent is None:
        raise ValueError("Нет базовой котировки Brent.")
    if None in starting_prices.values() or None in purchase_prices.values():
        raise ValueError("Не найдены котировки одной из бумаг на дату покупки или оценки.")

    starting_value = portfolio.value(positions, starting_prices)
    purchase_value = portfolio.value(positions, purchase_prices)
    paths = {branch: starting_prices.copy() for branch in ("base", "stress")}
    traded_brent = dict.fromkeys(paths, base_brent)
    previous_brent = dict.fromkeys(paths, base_brent)
    previous_value = dict.fromkeys(paths, starting_value)
    daily_rows = []
    position_rows = []

    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        # The model uses a weekday calendar. Actual quotes keep their own dates.
        advance = day > start and day.weekday() < 5
        actual_prices = {
            ticker: asset_response.last_close(histories[ticker], market_days[ticker], day)
            for ticker in tickers
        }
        actual_value = portfolio.value(positions, actual_prices)

        for branch, prices in paths.items():
            closure_active = branch == "stress" and day >= shock
            supply = oil_supply.evaluate(
                reference["world_supply"], reference["hormuz_flow"], closure_active
            )
            price = oil_price.equilibrium_price(base_brent, supply["supply_ratio"], elasticity)
            demand = oil_demand.quantity(reference["world_consumption"], price / base_brent, elasticity)
            stock_oil_return = price / traded_brent[branch] - 1 if advance else 0.0

            for position in positions:
                ticker, quantity = position["ticker"], position["quantity"]
                model = calibration[ticker]
                daily_return = model["alpha"] + model["beta_oil"] * stock_oil_return if advance else 0.0
                if daily_return <= -1:
                    raise ValueError(f"Шок выводит линейную модель {ticker} за допустимый диапазон.")
                prior_value = quantity * prices[ticker]
                prices[ticker] *= 1 + daily_return
                position_rows.append({
                    "date": day.isoformat(), "branch": branch, "ticker": ticker,
                    "quantity": quantity, "price_rub": prices[ticker],
                    "actual_price_rub": histories[ticker].get(day),
                    "daily_return": daily_return, "value_rub": quantity * prices[ticker],
                    "daily_pnl_rub": quantity * prices[ticker] - prior_value,
                    "pnl_rub": quantity * (prices[ticker] - starting_prices[ticker]),
                })

            value = portfolio.value(positions, prices)
            daily_rows.append({
                "date": day.isoformat(), "branch": branch, "closure_active": closure_active,
                "valuation_step": advance,
                **supply, "world_baseline_supply": reference["world_supply"],
                "actual_world_production_monthly": actual_production.get(day.year * 100 + day.month),
                "world_baseline_consumption": reference["world_consumption"],
                "modeled_oil_demand": demand, "brent_usd": price,
                "brent_daily_return": price / previous_brent[branch] - 1,
                "brent_return_applied_to_stocks": stock_oil_return,
                "actual_brent_usd": brent.get(day),
                "portfolio_rub": value, "actual_portfolio_rub": actual_value,
                "portfolio_daily_pnl_rub": value - previous_value[branch],
                "portfolio_pnl_rub": value - starting_value,
            })
            if advance:
                traded_brent[branch] = price
            previous_brent[branch] = price
            previous_value[branch] = value

    summary = {
        "starting_value_rub": starting_value,
        "estimated_purchase_value_rub": purchase_value,
        "base_value_rub": previous_value["base"],
        "stress_value_rub": previous_value["stress"],
        "actual_value_rub": actual_value,
        "stress_vs_base_rub": previous_value["stress"] - previous_value["base"],
        "stress_vs_start_pct": (previous_value["stress"] / starting_value - 1) * 100,
        "actual_vs_start_pct": (actual_value / starting_value - 1) * 100,
    }
    output = write_report(daily_rows, position_rows, {
        "request": request, "calibration": calibration, "oil_reference": reference,
        "actual_world_production_source": production_source,
        "brent_source": brent_source, "portfolio_prices_source": "T-Invest GetCandles",
        "history_start": HISTORY_START.isoformat(), "base_brent_usd": base_brent,
        "assumptions": [
            "Нулевой объём дополнительной компенсации в стресс-сценарии.",
            "Спрос и предложение уравниваются в долях от собственных базовых объёмов.",
            "Для модельных цен бумаг используются будни. Факт берётся по датам котировок.",
            "Фактические цены после даты оценки и историческое мировое производство используются для сравнения.",
        ],
        "summary": summary,
    }, shock)
    return {**summary, "output_directory": str(output)}
