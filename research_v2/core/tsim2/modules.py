"""MVP model as v2 modules. Math is imported from src/ where it is a pure function."""

from t_simulation import oil_demand as mvp_demand
from t_simulation import oil_price as mvp_price
from t_simulation import portfolio as mvp_portfolio

from .plan import Module


def _supply(i, _):
    loss = i["baseline_hormuz_flow"] * i["closure_fraction"]
    compensation = min(i["compensation_mbd"], loss)
    available = i["world_baseline_supply"] - loss + compensation
    return {"gross_supply_loss": loss, "supply_compensation": compensation,
            "available_oil_supply": available, "supply_ratio": available / i["world_baseline_supply"]}


STRAIT_SUPPLY = Module(
    "strait_supply", "2.0",
    requires=("world_baseline_supply", "baseline_hormuz_flow", "closure_fraction", "compensation_mbd"),
    provides=("gross_supply_loss", "supply_compensation", "available_oil_supply", "supply_ratio"),
    compute=_supply,
    doc="Потеря = поток × доля перекрытия; компенсация ограничена потерей. "
        "При доле 1 и компенсации 0 совпадает с oil_supply MVP.")


def _price(i, prev):
    price = mvp_price.equilibrium_price(i["base_brent_usd"], i["supply_ratio"], i["oil_demand_elasticity"])
    return {"brent_usd": price, "brent_daily_return": price / prev["brent_usd"] - 1}


OIL_PRICE = Module(
    "oil_price_equilibrium", "1.0",
    requires=("base_brent_usd", "supply_ratio", "oil_demand_elasticity"), lagged=("brent_usd",),
    provides=("brent_usd", "brent_daily_return"), compute=_price,
    doc="Мгновенное равновесие P = P0 · r^(−1/ε) (oil_price.equilibrium_price MVP).")

OIL_DEMAND = Module(
    "oil_demand", "1.0",
    requires=("world_baseline_consumption", "brent_usd", "base_brent_usd", "oil_demand_elasticity"),
    provides=("modeled_oil_demand",),
    compute=lambda i, _: {"modeled_oil_demand": mvp_demand.quantity(
        i["world_baseline_consumption"], i["brent_usd"] / i["base_brent_usd"], i["oil_demand_elasticity"])},
    doc="Спрос с постоянной эластичностью (oil_demand.quantity MVP).")


def _mark(i, prev):
    if not i["valuation_step"]:
        return {"brent_mark_usd": prev["brent_mark_usd"], "brent_return_for_assets": 0.0}
    return {"brent_mark_usd": i["brent_usd"],
            "brent_return_for_assets": i["brent_usd"] / prev["brent_mark_usd"] - 1}


BRENT_MARK = Module(
    "brent_mark", "1.0",
    requires=("brent_usd", "valuation_step"), lagged=("brent_mark_usd",),
    provides=("brent_mark_usd", "brent_return_for_assets"), compute=_mark,
    doc="Brent, накопленный между торговыми сессиями: заменяет ручной last_traded_brent_usd MVP.")


def _assets(i, prev):
    prices, rets = {}, {}
    for ticker, p in prev["asset_prices"].items():
        m = i["calibration"][ticker]
        r = m["alpha"] + m["beta_oil"] * i["brent_return_for_assets"] if i["valuation_step"] else 0.0
        rets[ticker], prices[ticker] = r, p * (1 + r)
    return {"asset_prices": prices, "asset_daily_returns": rets}


LINEAR_ASSETS = Module(
    "asset_response_linear", "1.0",
    requires=("valuation_step", "brent_return_for_assets", "calibration"), lagged=("asset_prices",),
    provides=("asset_prices", "asset_daily_returns"), compute=_assets,
    doc="r = α + β·ΔBrent на сессии (формула asset_response MVP).")


def _portfolio(i, prev):
    return mvp_portfolio.MODULE.compute({
        "asset_prices": i["asset_prices"], "asset_daily_returns": i["asset_daily_returns"],
        "positions": i["positions"], "previous_asset_prices": prev["asset_prices"],
        "starting_asset_prices": i["starting_asset_prices"], "previous_portfolio_rub": prev["portfolio_rub"],
        "starting_portfolio_rub": i["starting_portfolio_rub"]})


PORTFOLIO = Module(
    "portfolio", "1.0",
    requires=("asset_prices", "asset_daily_returns", "positions", "starting_asset_prices", "starting_portfolio_rub"),
    lagged=("asset_prices", "portfolio_rub"),
    provides=("position_valuations", "portfolio_rub", "portfolio_daily_pnl_rub", "portfolio_pnl_rub"),
    compute=_portfolio, doc="Переоценка позиций (portfolio.MODULE MVP).")

MVP_MODULES = (STRAIT_SUPPLY, OIL_PRICE, OIL_DEMAND, BRENT_MARK, LINEAR_ASSETS, PORTFOLIO)
