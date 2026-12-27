"""Version 1 of the offline, synthetic market used by the Hormuz library suites."""
from datetime import date, timedelta

TICKERS = "SBER T NLMK SNGS GAZP SIBN LKOH TATN MTSS NVTK TRNFP YDEX SBMM".split()
FLOW = "million_bbl/day"


def market_fixture(stage):
    fields, drivers, initial, observed, series = {}, {}, {}, {}, {}

    def field(name, unit="1", **limits):
        fields[name] = {"kind": "number", "unit": unit, **limits}

    def constant(name, value, unit="1", **limits):
        field(name, unit, **limits)
        drivers[name] = {"default": value}

    def history(name, dataset, unit, points):
        observed[name] = {"kind": "number", "unit": unit}
        series[name] = {"source": "synthetic_fixture", "dataset": dataset, "unit": unit, "rows": [
            {"day": day, "available_at": day + "T18:00:00Z", "revision": "1", "value": value}
            for day, value in points]}

    history("hormuz_flow", "eia.hormuz_oil_flow", FLOW, [("2026-02-25", 20)])
    constant("world_baseline_supply", 100, FLOW, minimum=5e-324)
    for name in ("hormuz_baseline_flow", "hormuz_scenario_flow", "gross_supply_loss",
                 "supply_compensation"):
        field(name, FLOW, minimum=0)
    field("available_oil_supply", FLOW, minimum=5e-324)
    field("supply_ratio", minimum=5e-324, maximum=1)
    fields["closure_active"] = {"kind": "bool"}
    drivers["closure_active"] = {"default": False, "periods": [
        {"start": "2026-02-27", "end": "2026-03-01", "value": True}]}
    if stage != "oil_supply":
        constant("base_brent_usd", 80, "USD/bbl", minimum=5e-324)
        constant("oil_demand_elasticity", 1, minimum=5e-324)
        field("brent_usd", "USD/bbl", minimum=5e-324)
        field("brent_daily_return")
        initial["brent_usd"] = [80]
    if stage == "oil_demand":
        constant("world_baseline_consumption", 100, FLOW, minimum=5e-324)
        field("modeled_oil_demand", FLOW, minimum=0)
    if stage in ("asset_response", "portfolio"):
        field("valuation_sequence", session_only=True)
        fields["valuation_step"] = {"kind": "bool"}
        field("last_traded_brent_usd", "USD/bbl", minimum=5e-324, session_only=True)
        field("brent_return_applied_to_stocks")
        initial.update(valuation_sequence=[0], last_traded_brent_usd=[80])
        dates = [(date(2025, 10, 1) + timedelta(days=i)).isoformat() for i in range(50)
                 if (date(2025, 10, 1) + timedelta(days=i)).weekday() < 5][:30]
        brent = [(d, 0.125 if i % 2 else -0.125) for i, d in enumerate(dates)]
        for ticker in TICKERS:
            beta = 0 if ticker == "SBMM" else 1 if ticker == "SBER" else 2
            seed = 100 if ticker == "SBMM" else 80
            if ticker != "SBMM":
                history("train_brent_" + ticker, "derived.brent_return_before_moex_close." + ticker, "1", brent)
            history("train_asset_" + ticker, "derived.moex_session_return." + ticker, "1",
                    [(d, beta*x) for d, x in brent])
            field("asset_fitted_return_" + ticker)
            field("asset_daily_return_" + ticker, minimum=-0.9999999999999999)
            field("asset_price_" + ticker, "RUB/share", minimum=5e-324, session_only=True)
            initial["asset_price_" + ticker] = [seed]
            if stage == "portfolio":
                constant("quantity_" + ticker, 1, "share")
                constant("starting_asset_price_" + ticker, seed, "RUB/share", minimum=5e-324)
                for prefix in ("position_value_", "position_daily_pnl_", "position_pnl_"):
                    field(prefix + ticker, "RUB")
        if stage == "portfolio":
            for name in ("portfolio_rub", "portfolio_daily_pnl_rub", "portfolio_pnl_rub", "starting_portfolio_rub"):
                field(name, "RUB")
            initial["portfolio_rub"] = [1060]
    spec = {"schema_version": "1", "fields": fields, "observed": observed, "drivers": drivers, "initial": initial,
            "timeline": {"start": "2026-02-26", "end": "2026-03-02", "sessions": ["2026-02-27", "2026-03-02"]},
            "reducers": {"available_oil_supply": {"mode": "baseline", "base": {"op": "current", "name": "world_baseline_supply"}}}}
    snapshot = {"schema_version": "1", "version": "hormuz-market-v1", "cutoff": "2026-02-26T00:00:00Z", "series": series}
    return spec, snapshot


def producer_expansion_fixture(stage):
    """A sustained upstream production increase, without any transit disruption."""
    spec, snapshot = market_fixture(stage)
    del spec["drivers"]["closure_active"], spec["drivers"]["world_baseline_supply"]
    for name in ("closure_active", "world_baseline_supply", "hormuz_baseline_flow", "hormuz_scenario_flow",
                 "gross_supply_loss", "supply_compensation", "available_oil_supply"):
        del spec["fields"][name]
    del spec["reducers"], spec["observed"]["hormuz_flow"], snapshot["series"]["hormuz_flow"]
    snapshot["version"] = "producer-expansion-v1"
    spec["fields"]["supply_ratio"]["maximum"] = 100
    spec["drivers"]["supply_ratio"] = {"default": 1, "periods": [
        {"start": "2026-02-27", "end": "2026-03-02", "value": 1.25}]}
    if stage == "portfolio":
        del spec["initial"]["portfolio_rub"]
    return spec, snapshot
