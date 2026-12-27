"""Compile an admitted, parameterized price-level comparison without a scenario manifest."""

from datetime import timedelta
from decimal import Decimal

# Field contract for the reviewed portfolio aggregation module. The digest pins
# its exact units, slot layout and one-step lag requirements (not the hypothesis).
PORTFOLIO_VERSION = 5
PORTFOLIO_SHA = bytes.fromhex("9d5d053c63e690a12f18c746c19e81c99884abb8d1f79bbfa93b43ad4b50e6ad")
SLOTS = ("SBER", "T", "NLMK", "SNGS", "GAZP", "SIBN", "LKOH", "TATN", "MTSS", "NVTK", "TRNFP", "YDEX", "SBMM")
ROLE = "equity_price_level"
BASE_PRICE_SHA = bytes.fromhex("c0ce20e809e9796628cf3372cc3045f5fe25fef0ed877fc694af6c9d327793c1")
BASE_PRICE_SLOTS = frozenset({"NLMK", "SBER", "T", "YDEX"})


def _price_slots(ref, tickers):
    if ref is not None and ref.version == 1 and ref.sha256 == BASE_PRICE_SHA and set(tickers) <= BASE_PRICE_SLOTS:
        return BASE_PRICE_SLOTS
    return tickers
MAX_AGE = 7
MAX_PRICE_SHOCK_PCT = 50
PRICE_SENSITIVITY_PCT = (5, 10, 15)


def describe(ref):
    return {"id": ref.id, "version": ref.version, "sha256": ref.sha256.hex()}


def compatible_price_module(doc, ref, tickers):
    if not isinstance(doc, dict) or doc.keys() != {"schema_version", "id", "version", "definition"}:
        return False
    definition = doc["definition"]
    if (str(doc["schema_version"]) != "1" or doc["id"] != ref.id or doc["version"] != ref.version
            or not isinstance(definition, dict) or not definition.keys() <= {"inputs", "outputs", "contributions"}
            or definition.get("inputs") or definition.get("contributions")):
        return False
    tickers = _price_slots(ref, tickers)
    outputs = definition.get("outputs")
    if not isinstance(outputs, dict) or set(outputs) != {f"asset_price_{ticker}" for ticker in tickers}:
        return False
    for ticker in tickers:
        operands = [{"op": "current", "name": name} for name in (
            f"starting_asset_price_{ticker}", f"equity_price_ratio_{ticker}")]
        if outputs[f"asset_price_{ticker}"] not in ({"op": "multiply", "args": operands},
                                                   {"op": "multiply", "args": operands[::-1]}):
            return False
    return True


def valuation_day(as_of):
    day = as_of + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def build_entry(portfolio, start, ratios, valuation_ref, price_ref):
    fields, drivers, initial, marks = {}, {}, {}, {}
    price_slots = _price_slots(price_ref, ratios)

    def field(name, unit, bounds=None):
        fields[name] = {"kind": "number", "unit": unit}
        if bounds:
            fields[name].update(minimum=bounds[0], maximum=bounds[1])

    for ticker in SLOTS:
        mark, price, quantity = (prefix + ticker for prefix in ("starting_asset_price_", "asset_price_", "quantity_"))
        field(mark, "RUB/share", (0.01, 1e9))
        field(price, "RUB/share", (0.005, 1.5e9))
        field(quantity, "share", (-1e12, 1e12))
        for prefix in ("position_value_", "position_daily_pnl_", "position_pnl_"):
            field(prefix + ticker, "RUB")
        drivers[quantity] = {"default": float(portfolio[3].get(ticker, 0))}
        # Unheld slots of the approved module have zero quantity. Their inert
        # seed is a contract constant, not a quoted mark or a portfolio position.
        targets = [mark] if ticker in price_slots else [mark, price]
        for target in targets:
            drivers[target] = {"default": 1}
        initial[price] = [1]
        if ticker in portfolio[3]:
            marks[ticker] = {"dataset": f"moex.close.{ticker}", "unit": "RUB/share", "max_age_days": MAX_AGE,
                             "drivers": targets, "initial": [price]}
        if ticker in price_slots:
            ratio = f"equity_price_ratio_{ticker}"
            field(ratio, "1", (0.5, 1.5))
            drivers[ratio] = {"default": 1}
    for key in ("portfolio_rub", "portfolio_daily_pnl_rub", "portfolio_pnl_rub", "starting_portfolio_rub",
                *(f"{prefix}{i}" for prefix in ("valuation_running_", "initial_valuation_running_")
                  for i in range(3, 13))):
        field(key, "RUB")
    value_date = start.isoformat()
    base = {"schema_version": "1", "fields": fields, "observed": {}, "drivers": drivers, "initial": initial,
            "timeline": {"start": value_date, "end": value_date, "sessions": [value_date]}}
    modules = [describe(valuation_ref)]
    missing = {}
    if price_ref is not None:
        modules.append(describe(price_ref))
    else:
        formulas = "; ".join(f"asset_price_{t} (RUB/share) = starting_asset_price_{t} "
                             f"(RUB/share, caller bounds [0.01, 1000000000]) * "
                             f"equity_price_ratio_{t} (unit 1, range [0.5, 1.5])" for t in sorted(ratios))
        missing[ROLE] = {"requirements": "Emit exactly these independent binary multiply expressions with "
                        "two current-field operands, no other operators, history, inputs, feedback or contributions: "
                        + formulas, "outputs": [f"asset_price_{t}" for t in sorted(ratios)]}
    return {"portfolio_snapshot_id": portfolio[0], "portfolio_sha256": portfolio[1], "base": base, "bindings": {},
            "history_start": (start - timedelta(days=MAX_AGE)).isoformat(), "market_baselines": marks,
            "modules": modules, "missing_modules": missing,
            "stress_drivers": {f"equity_price_ratio_{ticker}": {"default": float(ratio)}
                               for ticker, ratio in ratios.items()}}


def sensitivity(shocks, ratios, marks, quantities):
    """Linear attribution for the same, pinned starting marks. No extra execution."""
    if not any(item["basis"] == "qualitative" for item in shocks):
        return None
    values = []
    for pct in PRICE_SENSITIVITY_PCT:
        scale = Decimal(pct) / 100
        total = Decimal(0)
        for item in shocks:
            ticker = item["ticker"]
            move = (scale if item["direction"] == "up" else -scale) if item["basis"] == "qualitative" else ratios[ticker] - 1
            total += quantities[ticker] * Decimal(str(marks[ticker].value)) * move
        values.append(f"{pct}% → {total:+.2f} ₽")
    return "Чувствительность к масштабу условного шока (прочие параметры фиксированы): " + "; ".join(values) + "."
