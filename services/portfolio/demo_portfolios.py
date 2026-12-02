"""Construct explicitly synthetic holdings from verified per-security RUB marks."""

import argparse
import hashlib
import json
from datetime import datetime
from decimal import Decimal, localcontext
from pathlib import Path

from portfolio_snapshot import parse_portfolio
from tinvest_snapshot import publish

WEIGHTS = {
    "oil": {"LKOH": 45, "TATN": 30, "SIBN": 25},
    "diversified": {"SBER": 25, "LKOH": 20, "YDEX": 20, "MTSS": 15, "NLMK": 10, "SBMM": 10},
    "reserve": {"SBMM": 60, "SBER": 15, "LKOH": 10, "YDEX": 10, "MTSS": 5},
    "oil-rebalanced": {"LKOH": 25, "TATN": 30, "SIBN": 25, "SBMM": 20},
}
DEMO_NOTIONAL = Decimal(1_000_000)


def make_portfolios(marks, as_of):
    """Use a common valuation timestamp; quantities are synthetic fractional units."""
    stamp = datetime.fromisoformat(as_of)
    if stamp.utcoffset() is None:
        raise ValueError("demo marks require an explicit valuation timezone")
    missing = {ticker for weights in WEIGHTS.values() for ticker in weights} - marks.keys()
    if missing:
        raise ValueError(f"missing RUB marks: {', '.join(sorted(missing))}")
    result = {}
    for key, weights in WEIGHTS.items():
        positions = []
        for ticker, weight in weights.items():
            info = marks[ticker]
            mark = Decimal(info["close_rub"])
            if not mark.is_finite() or mark <= 0 or not info.get("source"):
                raise ValueError(f"{ticker}: expected a positive sourced RUB mark")
            available = datetime.fromisoformat(info["available_at"]) if info["available_at"] else None
            if available is None or available.utcoffset() is None or available > stamp:
                raise ValueError(f"{ticker}: mark not yet available at valuation time")
            value = DEMO_NOTIONAL * weight / 100
            with localcontext() as ctx:
                ctx.prec = 24
                quantity = value / mark
            positions.append({
                "ticker": ticker, "instrument_uid": info["instrument_uid"],
                "instrument_type": "etf" if ticker == "SBMM" else "share",
                "quantity_unit": "security", "quantity": format(quantity, "f"),
                "position_value_in_valuation_currency": format(value, "f"),
                "demo_close_rub": format(mark, "f"),
                "demo_price_available_at": available.isoformat(),
                "demo_price_source": info["source"],
            })
        identity = hashlib.sha256(json.dumps([stamp.isoformat(), positions], sort_keys=True).encode()).hexdigest()
        document = {"portfolio_snapshot_id": f"demo-{key}-{identity[:24]}",
                    "as_of": stamp.isoformat(), "valuation_currency": "RUB",
                    "total_positions_value": str(DEMO_NOTIONAL), "positions": positions,
                    "synthetic_holdings": True}
        raw = json.dumps(document, allow_nan=False, sort_keys=True, indent=2).encode() + b"\n"
        parse_portfolio(raw)
        result[key] = raw
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("marks", type=Path, help="JSON with as_of and marks keyed by ticker")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    data = json.loads(args.marks.read_text(encoding="utf-8"))
    portfolios = make_portfolios(data["marks"], data["as_of"])
    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    for key, raw in portfolios.items():
        publish(args.output / f"{key}.json", raw)


if __name__ == "__main__":
    main()
