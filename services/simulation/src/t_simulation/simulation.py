"""Run the MVP oil shock on the base and stress portfolio paths."""

from datetime import UTC, date, datetime, timedelta

from . import asset_response, oil_demand, oil_price, oil_supply, portfolio
from .contracts import ModulePlan
from .data import InvestData, historical_oil_balance, oil_reference
from .report import write_report
from .snapshot_data import comparison_data, valuation_data


HISTORY_START = date(2024, 1, 1)


def simulate(request, *, snapshot=None, evaluation_snapshot=None):
    """Считает сценарий по исходному снимку или загружает данные напрямую."""
    started_at = datetime.now(UTC)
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

    snapshot_metadata = {}
    if snapshot is None:
        if evaluation_snapshot is not None:
            raise ValueError("Для снимка фактических данных нужен исходный снимок.")
        reference = oil_reference(start)
        actual_oil, actual_oil_source = historical_oil_balance()
        invest = InvestData()
        histories = {
            ticker: invest.closes(invest.instrument(ticker), HISTORY_START, end)
            for ticker in tickers
        }
        brent, brent_source = invest.brent_spot(HISTORY_START, end)
        actual_histories, actual_brent = histories, brent
    else:
        reference, histories, brent = valuation_data(snapshot, tickers, start)
        actual_histories, actual_brent, actual_oil, actual_oil_source = comparison_data(
            evaluation_snapshot, tickers, end
        )
        brent_source = "FRED DCOILBRENTEU"
        snapshot_metadata["snapshots"] = {
            "valuation_as_of": snapshot["as_of"],
            "evaluation_as_of": evaluation_snapshot["as_of"] if evaluation_snapshot is not None else None,
            "data_note": snapshot.get("data_note"),
        }
    market_days = {ticker: sorted(histories[ticker]) for ticker in tickers}
    actual_market_days = {ticker: sorted(actual_histories[ticker]) for ticker in tickers}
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
    common_inputs = {
        "world_baseline_supply": reference["world_supply"],
        "world_baseline_consumption": reference["world_consumption"],
        "baseline_hormuz_flow": reference["hormuz_flow"],
        "base_brent_usd": base_brent,
        "oil_demand_elasticity": elasticity,
        "calibration": calibration,
        "positions": positions,
        "starting_asset_prices": starting_prices,
        "starting_portfolio_rub": starting_value,
    }
    plan = ModulePlan(
        (oil_supply.MODULE, oil_price.MODULE, oil_demand.MODULE,
         asset_response.MODULE, portfolio.MODULE),
        (*common_inputs, "closure_active", "valuation_step", "previous_brent_usd",
         "last_traded_brent_usd", "previous_asset_prices", "previous_portfolio_rub"),
    )
    paths = {branch: starting_prices.copy() for branch in ("base", "stress")}
    traded_brent = dict.fromkeys(paths, base_brent)
    previous_brent = dict.fromkeys(paths, base_brent)
    previous_value = dict.fromkeys(paths, starting_value)
    daily_rows = []
    position_rows = []

    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        month = day.year * 100 + day.month
        # The model uses a weekday calendar. Actual quotes keep their own dates.
        advance = day > start and day.weekday() < 5
        actual_prices = {
            ticker: asset_response.last_close(actual_histories[ticker], actual_market_days[ticker], day)
            for ticker in tickers
        }
        actual_value = None
        if None not in actual_prices.values():
            actual_value = portfolio.value(positions, actual_prices)

        for branch, prices in paths.items():
            closure_active = branch == "stress" and day >= shock
            state = plan.compute({
                **common_inputs,
                "closure_active": closure_active,
                "valuation_step": advance,
                "previous_brent_usd": previous_brent[branch],
                "last_traded_brent_usd": traded_brent[branch],
                "previous_asset_prices": prices,
                "previous_portfolio_rub": previous_value[branch],
            })
            for valuation in state["position_valuations"]:
                position_rows.append({
                    "date": day.isoformat(), "branch": branch,
                    "ticker": valuation["ticker"], "quantity": valuation["quantity"],
                    "price_rub": valuation["price_rub"],
                    "actual_price_rub": actual_histories[valuation["ticker"]].get(day),
                    **valuation,
                })
            daily_rows.append({
                "date": day.isoformat(), "branch": branch, "closure_active": closure_active,
                "valuation_step": advance,
                **{field: state[field] for field in oil_supply.MODULE.provides},
                "world_baseline_supply": state["world_baseline_supply"],
                "actual_world_production_monthly": actual_oil["papr_world"].get(month),
                "actual_world_consumption_monthly": actual_oil["patc_world"].get(month),
                "world_baseline_consumption": state["world_baseline_consumption"],
                "modeled_oil_demand": state["modeled_oil_demand"],
                "brent_usd": state["brent_usd"],
                "brent_daily_return": state["brent_daily_return"],
                "brent_return_applied_to_stocks": state["brent_return_applied_to_stocks"],
                "actual_brent_usd": actual_brent.get(day),
                "portfolio_rub": state["portfolio_rub"], "actual_portfolio_rub": actual_value,
                "portfolio_daily_pnl_rub": state["portfolio_daily_pnl_rub"],
                "portfolio_pnl_rub": state["portfolio_pnl_rub"],
            })
            paths[branch] = state["asset_prices"]
            if advance:
                traded_brent[branch] = state["brent_usd"]
            previous_brent[branch] = state["brent_usd"]
            previous_value[branch] = state["portfolio_rub"]

    summary = {
        "starting_value_rub": starting_value,
        "estimated_purchase_value_rub": purchase_value,
        "base_value_rub": previous_value["base"],
        "stress_value_rub": previous_value["stress"],
        "actual_value_rub": actual_value,
        "stress_vs_base_rub": previous_value["stress"] - previous_value["base"],
        "stress_vs_start_pct": (previous_value["stress"] / starting_value - 1) * 100,
        "actual_vs_start_pct": (actual_value / starting_value - 1) * 100 if actual_value is not None else None,
    }
    output = write_report(daily_rows, position_rows, {
        "request": request, "calibration": calibration, "oil_reference": reference,
        "actual_oil_balance_source": actual_oil_source,
        "brent_source": brent_source, "portfolio_prices_source": "T-Invest GetCandles",
        "history_start": HISTORY_START.isoformat(), "base_brent_usd": base_brent,
        "module_order": [module.name for module in plan.modules],
        "assumptions": [
            "Нулевой объём дополнительной компенсации в стресс-сценарии.",
            "Спрос и предложение уравниваются в долях от собственных базовых объёмов.",
            "Для модельных цен бумаг используются будни. Факт берётся по датам котировок.",
            "Фактические цены после даты оценки и исторический нефтяной баланс используются для сравнения.",
        ],
        "summary": summary,
        **snapshot_metadata,
    }, shock, started_at)
    return {**summary, "output_directory": str(output)}
