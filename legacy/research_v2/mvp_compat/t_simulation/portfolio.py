"""Value a fixed portfolio at a set of ruble prices."""

from .contracts import Fields, SimulationModule


def value(positions, prices):
    return sum(position["quantity"] * prices[position["ticker"]] for position in positions)


def _compute(inputs: Fields) -> Fields:
    prices = inputs["asset_prices"]
    positions = inputs["positions"]
    total = value(positions, prices)
    valuations = []
    for position in positions:
        ticker, quantity = position["ticker"], position["quantity"]
        price = prices[ticker]
        current_value = quantity * price
        valuations.append({
            "ticker": ticker,
            "quantity": quantity,
            "price_rub": price,
            "daily_return": inputs["asset_daily_returns"][ticker],
            "value_rub": current_value,
            "daily_pnl_rub": current_value - quantity * inputs["previous_asset_prices"][ticker],
            "pnl_rub": quantity * (price - inputs["starting_asset_prices"][ticker]),
        })
    return {
        "position_valuations": valuations,
        "portfolio_rub": total,
        "portfolio_daily_pnl_rub": total - inputs["previous_portfolio_rub"],
        "portfolio_pnl_rub": total - inputs["starting_portfolio_rub"],
    }


MODULE = SimulationModule(
    name="portfolio",
    requires=(
        "asset_prices", "asset_daily_returns", "positions", "previous_asset_prices",
        "starting_asset_prices", "previous_portfolio_rub", "starting_portfolio_rub",
    ),
    provides=("position_valuations", "portfolio_rub", "portfolio_daily_pnl_rub", "portfolio_pnl_rub"),
    compute=_compute,
)
