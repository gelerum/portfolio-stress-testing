"""Calibrate daily equity returns against available Brent observations."""

from bisect import bisect_left, bisect_right
from statistics import covariance, mean, variance


def last_close(prices, days, day, *, same_day=True):
    index = (bisect_right if same_day else bisect_left)(days, day)
    if index == 0:
        return None
    return prices[days[index - 1]]


def calibrate(prices, brent, as_of, ticker):
    sessions = sorted(day for day in prices if day <= as_of)
    if ticker == "SBMM":
        returns = [prices[day] / prices[prior] - 1 for prior, day in zip(sessions, sessions[1:])]
        if not returns:
            raise ValueError("Недостаточно истории для SBMM.")
        return {"alpha": mean(returns), "beta_oil": 0.0, "observations": len(returns)}

    oil_days = sorted(day for day in brent if day < as_of)
    oil_returns = []
    stock_returns = []
    for prior, day in zip(sessions, sessions[1:]):
        # A date-only Brent observation may be published after the equity close.
        previous_oil_index = bisect_left(oil_days, prior)
        oil_index = bisect_left(oil_days, day)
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
