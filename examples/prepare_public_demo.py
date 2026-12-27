"""Prepare the diversified educational demo and its explicit stress contracts."""

import argparse
import copy
import hashlib
import json
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs/research/artifacts/rebalance-acceptance/manifest.json"
# Values are illustrative allocations, not recommendations.
WEIGHTS = {"SBER": 16, "T": 24, "NLMK": 10, "SNGS": 4, "GAZP": 5, "SIBN": 4, "LKOH": 8,
           "TATN": 5, "MTSS": 8, "NVTK": 5, "TRNFP": 3, "YDEX": 8}
STOCK_BUDGET = Decimal(900_000)
BONDS = (
    ("RU000A107RZ0", "ГК Самолет БО-П13"),
    ("SU26238RMFS4", "ОФЗ 26238"),
    ("SU26243RMFS4", "ОФЗ 26243"),
)
BOND_VALUE = Decimal(50_000)
BOND_LIMITATION = "Оценка облигаций условна и постоянна на графике; эти стресс-сценарии их не моделируют."
ISSUERS = {"SBER": "Сбербанк", "T": "Т-Технологии", "NLMK": "НЛМК", "SNGS": "Сургутнефтегаз",
           "GAZP": "Газпром", "SIBN": "Газпром нефть", "LKOH": "Лукойл", "TATN": "Татнефть",
           "MTSS": "МТС", "NVTK": "НОВАТЭК", "TRNFP": "Транснефть", "YDEX": "Яндекс"}


def encoded(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def direct_equity_shock(item, top, shocks, tag, title):
    entry = copy.deepcopy(item)
    entry.pop("variant_group")
    base = entry["base"]
    base["observed"] = {}
    for key in list(base["fields"]):
        if key.startswith(("asset_fitted_return_", "asset_daily_return_")) or key in {
            "supply_ratio", "base_brent_usd", "oil_demand_elasticity", "brent_usd", "brent_daily_return",
            "last_traded_brent_usd", "brent_return_applied_to_stocks", "valuation_sequence", "valuation_step",
        }:
            base["fields"].pop(key)
            base["drivers"].pop(key, None)
            base["initial"].pop(key, None)
    entry["market_baselines"].pop("brent")
    for ticker in (*WEIGHTS, "SBMM"):
        price = f"asset_price_{ticker}"
        if ticker not in shocks:
            base["fields"][price].pop("session_only", None)
            base["drivers"][price] = copy.deepcopy(base["drivers"][f"starting_asset_price_{ticker}"])
            entry["market_baselines"][ticker]["drivers"].append(price)
    missing = {}
    for role, tickers in (("equity_shock_leader", top[:1]), ("equity_shock_followers", top[1:])):
        active = [ticker for ticker in tickers if ticker in shocks]
        if active:
            formulas = "; ".join(f"asset_price_{t} (RUB/share) = starting_asset_price_{t} "
                                 "(RUB/share, caller bounds [0.01, 1000000000]) "
                                 f"* equity_price_ratio_{t} (unit 1, range [0.5, 1.5])" for t in active)
            missing[role] = {
                "requirements": f"At each session emit only these independent prices: {formulas}. "
                                "No history, lags, cross-ticker effects, or compounding.",
                "outputs": [f"asset_price_{t}" for t in active],
            }
    for ticker in shocks:
        base["fields"][f"starting_asset_price_{ticker}"].update(minimum=0.01, maximum=1e9)
        base["fields"][f"asset_price_{ticker}"].update(minimum=0.005, maximum=1.5e9)
        ratio = f"equity_price_ratio_{ticker}"
        base["fields"][ratio] = {"kind": "number", "unit": "1", "minimum": 0.5, "maximum": 1.5}
        base["drivers"][ratio] = {"default": 1}
    entry.update(scenario_id=f"demo-direct-{tag}", title=title, custom_oil_supply=False,
                 direct_equity_recommendation=True,
                 description="Прямой шок цены; остальные цены и количество бумаг неизменны.",
                 source="Учебное допущение, не новость", source_ids=[f"demo:direct-{tag}"],
                 assumptions=[f"{ticker}: условное снижение цены на {round((1 - ratio) * 100)}%."
                              for ticker, ratio in shocks.items()] + [BOND_LIMITATION],
                 bindings={}, modules=[ref for ref in entry["modules"] if ref["id"] == "portfolio"],
                 missing_modules=missing,
                 stress_drivers={f"equity_price_ratio_{ticker}": {"default": ratio}
                                 for ticker, ratio in shocks.items()})
    return entry


def prepare(archive):
    item = json.loads(EVIDENCE.read_bytes())["scenarios"][0]
    # Keep the prior transfer example separate. This demo holds stocks in both branches.
    item.pop("rebalance")
    if sum(WEIGHTS.values()) != 100:
        raise ValueError("demo weights must add up to 100%")
    series = json.loads(archive.read_bytes())["series"]
    positions, closes = [], {}
    for ticker, weight in WEIGHTS.items():
        marks = {}
        for feed in series[f"moex.close.{ticker}"]:
            for day, close, available, _ in feed["observations"]:
                if close is not None and available and day <= "2026-11-27" and available <= "2026-11-28":
                    if day in marks:
                        raise ValueError(f"Duplicate eligible close for {ticker} on {day}")
                    marks[day] = Decimal(str(close))
        mark = marks["2026-11-27"]
        closes[ticker] = marks
        target = STOCK_BUDGET * weight / 100
        # Keep the decimal spelling stable through the two JSON contracts.
        qty = (target / mark).quantize(Decimal("0.000001"))
        positions.append({"ticker": ticker, "name": ISSUERS[ticker], "instrument_uid": f"demo-{ticker}",
                          "instrument_type": "share",
                          "quantity_unit": "security", "quantity": str(qty),
                          "position_value_in_valuation_currency": str(target), "demo_close_rub": str(mark)})
    stamp = "2026-11-28T00:00:00Z"
    shared_days = sorted(set.intersection(*(set(marks) for marks in closes.values())))[-370:]
    # Fixed educational values, not quoted bond prices or stress inputs.
    bonds = [{"ticker": ticker, "name": name, "instrument_uid": f"demo-{ticker}",
              "instrument_type": "bond", "quantity_unit": "security", "quantity": "50",
              "position_value_in_valuation_currency": str(BOND_VALUE)} for ticker, name in BONDS]
    bond_value = BOND_VALUE * len(bonds)
    path = [{"date": day, "valueRub": float(bond_value + sum(Decimal(pos["quantity"]) * closes[pos["ticker"]][day]
                                                            for pos in positions).quantize(Decimal("0.01")))}
            for day in shared_days]
    holdings = [*positions, *bonds]
    identity = hashlib.sha256(encoded([stamp, holdings, path])).hexdigest()[:24]
    portfolio = {"portfolio_snapshot_id": f"demo-diversified-{identity}", "as_of": stamp,
                 "valuation_currency": "RUB", "total_positions_value": str(STOCK_BUDGET + bond_value),
                 "synthetic_holdings": True, "positions": holdings, "demo_value_history": path}
    raw = encoded(portfolio)
    item["portfolio_snapshot_id"] = portfolio["portfolio_snapshot_id"]
    item["portfolio_sha256"] = hashlib.sha256(raw).hexdigest()
    for pos in positions:
        item["base"]["drivers"][f"quantity_{pos['ticker']}"] = {"default": float(pos["quantity"])}
    common = ["Учебные позиции фиксированы в обеих ветках. Цены акций взяты из архива.",
              BOND_LIMITATION, "Эластичность спроса задана равной 1; горизонт — одна сессия. Это не прогноз."]
    group = {"id": "brent-supply", "title": "Изменение предложения нефти",
             "description": "Как изменение предложения нефти через цену Brent влияет на позиции портфеля?"}
    item.update(scenario_id="demo-diversified-brent-cut-5", custom_oil_supply=True,
                variant_group={**group, "label": "−5%"},
                title="Сокращение предложения нефти на 5%",
                description="Что изменится для позиций портфеля при шоке предложения через цену Brent?",
                assumptions=["Условное снижение предложения нефти на 5%, не извлечено из новости.", *common])
    scenarios = [item]
    for tag, ratio, label, text in [("cut-10", .90, "−10%", "Сокращение предложения нефти на 10%"),
                                   ("rise-5", 1.05, "+5%", "Рост предложения нефти на 5%"),
                                   ("rise-10", 1.10, "+10%", "Рост предложения нефти на 10%")]:
        variant = copy.deepcopy(item)
        variant.update(scenario_id=f"demo-diversified-brent-{tag}", custom_oil_supply=False, title=text,
                       variant_group={**group, "label": label},
                       description="Учебная гипотеза: эффект через Brent и оценку рублёвых позиций.",
                       source="Учебное допущение, не новость", source_ids=[f"demo:oil-supply-{tag}"],
                       assumptions=[text + "; величина задана, а не извлечена из новости.", *common],
                       stress_drivers={"supply_ratio": {"default": ratio}})
        scenarios.append(variant)
    top = sorted(WEIGHTS, key=WEIGHTS.__getitem__, reverse=True)[:3]
    scenarios.extend([
        direct_equity_shock(item, top, {top[0]: .90}, "leader", f"Снижение крупнейшей позиции — {top[0]}"),
        direct_equity_shock(item, top, dict(zip(top, (.90, .92, .94), strict=True)), "top-three",
                            "Одновременное снижение позиций"),
    ])
    return raw, encoded({"schema_version": 1, "scenarios": scenarios})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    snapshot, manifest = prepare(args.archive)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "portfolio.json").write_bytes(snapshot)
    (args.output / "manifest.json").write_bytes(manifest)


if __name__ == "__main__":
    main()
