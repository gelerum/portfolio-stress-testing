"""Calibrate and apply daily asset responses to Brent."""

from bisect import bisect_left, bisect_right
from datetime import date
from statistics import covariance, mean, variance

from .contracts import Fields, SimulationModule


def last_close(prices, days, day, *, same_day=True):
    index = (bisect_right if same_day else bisect_left)(days, day)
    if index == 0:
        return None
    return prices[days[index - 1]]


def brent_by_availability(observations):
    """На каждую дату публикации выбирает последнее известное наблюдение."""
    latest_day = date.min
    prices = {}
    for day, value, known_on in sorted(observations, key=lambda row: (row[2], row[0])):
        if day >= latest_day:
            prices[known_on] = value
            latest_day = day
    return prices


def calibrate(prices, brent, as_of, ticker, *, use_availability_dates=False):
    sessions = sorted(day for day in prices if day <= as_of)
    if ticker == "SBMM":
        returns = [prices[day] / prices[prior] - 1 for prior, day in zip(sessions, sessions[1:])]
        if not returns:
            raise ValueError("Недостаточно истории для SBMM.")
        return {"alpha": mean(returns), "beta_oil": 0.0, "observations": len(returns)}

    oil_days = sorted(day for day in brent if day <= as_of)
    lookup = bisect_right if use_availability_dates else bisect_left
    oil_returns = []
    stock_returns = []
    for prior, day in zip(sessions, sessions[1:]):
        previous_oil_index = lookup(oil_days, prior)
        oil_index = lookup(oil_days, day)
        if 0 < previous_oil_index < oil_index:
            oil_returns.append(brent[oil_days[oil_index - 1]] / brent[oil_days[previous_oil_index - 1]] - 1)
            stock_returns.append(prices[day] / prices[prior] - 1)
    if len(oil_returns) < 30 or variance(oil_returns) == 0:
        raise ValueError(f"Недостаточно сопоставимых данных для {ticker}.")
    beta = covariance(oil_returns, stock_returns) / variance(oil_returns)
    return {
        "alpha": mean(stock_returns) - beta * mean(oil_returns),
        "beta_oil": beta,
        "observations": len(oil_returns),
    }


def _compute(inputs: Fields) -> Fields:
    advance = inputs["valuation_step"]
    oil_return = inputs["brent_usd"] / inputs["last_traded_brent_usd"] - 1 if advance else 0.0
    prices = {}
    returns = {}
    for ticker, previous_price in inputs["previous_asset_prices"].items():
        model = inputs["calibration"][ticker]
        daily_return = model["alpha"] + model["beta_oil"] * oil_return if advance else 0.0
        if daily_return <= -1:
            raise ValueError(f"Шок выводит линейную модель {ticker} за допустимый диапазон.")
        returns[ticker] = daily_return
        prices[ticker] = previous_price * (1 + daily_return)
    return {
        "asset_prices": prices,
        "asset_daily_returns": returns,
        "brent_return_applied_to_stocks": oil_return,
    }


MODULE = SimulationModule(
    name="asset_response",
    requires=(
        "valuation_step", "brent_usd", "last_traded_brent_usd",
        "previous_asset_prices", "calibration",
    ),
    provides=("asset_prices", "asset_daily_returns", "brent_return_applied_to_stocks"),
    compute=_compute,
)
