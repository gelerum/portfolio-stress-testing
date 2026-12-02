"""Deterministic wiring check; the test expressions are not Registry approvals."""

import copy

import pytest
from prepare_public_demo import EVIDENCE, ROOT, WEIGHTS, direct_equity_shock, encoded
from simulation_engine.runner import simulate
from simulation_engine.documents import read_module


@pytest.mark.parametrize("shocks", [{"SBER": .90}, {"SBER": .90, "YDEX": .92, "NLMK": .94}])
def test_full_portfolio_direct_equity_delta(shocks):
    import json

    item = json.loads(EVIDENCE.read_bytes())["scenarios"][0]
    item.pop("rebalance")
    item["variant_group"] = {}
    entry = direct_equity_shock(item, ["SBER", "YDEX", "NLMK"], shocks, "test", "Test")
    base = entry["base"]
    portfolio = read_module((ROOT / "services/module-registry/modules/base/portfolio.v3.yaml").read_bytes())
    base["modules"] = {portfolio.id: portfolio.definition.model_dump(mode="json", exclude_unset=True)}
    for role, contract in entry["missing_modules"].items():
        base["modules"][role] = {"outputs": {name: {"op": "multiply", "args": [
            {"op": "current", "name": f"starting_{name}"},
            {"op": "current", "name": f"equity_price_ratio_{name.removeprefix('asset_price_')}"},
        ]} for name in contract["outputs"]}}
    marks = {ticker: 100 + i * 10 for i, ticker in enumerate((*WEIGHTS, "SBMM"))}
    for ticker, targets in entry["market_baselines"].items():
        for field in targets["drivers"]:
            base["drivers"][field]["default"] = marks[ticker]
        for field in targets["initial"]:
            base["initial"][field] = [marks[ticker]]
        base["drivers"][f"quantity_{ticker}"]["default"] = 0 if ticker == "SBMM" else WEIGHTS[ticker]
    stress = copy.deepcopy(base)
    stress["drivers"].update(entry["stress_drivers"])
    snapshot = encoded({"schema_version": "1", "version": "direct-test", "cutoff": "2026-11-28T00:00:00Z",
                        "series": {}})
    b, s = (simulate(encoded(doc), snapshot).days[0].values for doc in (base, stress))
    assert len(entry["missing_modules"]) == (1 if len(shocks) == 1 else 2)
    assert b["portfolio_rub"] == pytest.approx(sum(WEIGHTS[t] * marks[t] for t in WEIGHTS))
    assert s["portfolio_rub"] - b["portfolio_rub"] == pytest.approx(
        sum(WEIGHTS[t] * marks[t] * (ratio - 1) for t, ratio in shocks.items()))
    for ticker in WEIGHTS:
        field = f"position_value_{ticker}"
        assert s[field] == pytest.approx(b[field] * shocks.get(ticker, 1))
