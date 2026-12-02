from math import fsum

import pytest
from hold_rebalance_cycle import MARKS, evaluate, grid, horizon, paths, same_endpoint


@pytest.fixture(scope="module")
def engine_paths():
    return paths()[:2]


def test_flat_path_reconciles_cost_target_and_cash():
    x = evaluate([("start", MARKS)])
    assert x["end"]["delta"] == pytest.approx(-x["fee"])
    assert x["fee"] == pytest.approx(x["turnover"] * 0.001)
    assert x["end"]["reserve_pct"] == pytest.approx(20)
    assert x["end"]["cash"] == pytest.approx(0, abs=1e-8)
    assert fsum(x["end"]["contributions"].values()) == pytest.approx(x["end"]["delta"])


def test_hold_and_zero_stress_controls(engine_paths):
    base, stress = engine_paths
    assert all(r["delta"] == 0 for r in evaluate(stress, weight=0)["series"])
    results = grid(base, stress)
    assert len(results) == 20
    assert all(
        r["base_end_delta"] == r["stress_end_delta"] for r in results if r["amp"] == 0
    )
    # Independent gross hold/shift checkpoints from the pinned Hormuz example.
    gross = next(r for r in results if r["amp"] == 1 and r["bp"] == 0)
    assert gross["stress_end_delta"] == pytest.approx(20_000)
    assert gross["worst"]["delta"] == pytest.approx(-100_000)


def test_delayed_fill_has_no_effect_before_execution(engine_paths):
    _, stress = engine_paths
    x = evaluate(stress, at=len(stress) - 1)
    assert all(r["delta"] == 0 for r in x["series"][:-1])
    assert x["end"]["delta"] == pytest.approx(-x["fee"])
    assert x["partial"]


def test_separate_sale_does_not_create_reserve_position(engine_paths):
    _, stress = engine_paths
    separate = evaluate(stress, weight=0.05, lot=10, capital=25_000)
    paired = evaluate(
        stress, weight=0.05, lot=10, capital=25_000, require_both_legs=True
    )
    assert separate["end"]["reserve_pct"] == 0
    assert separate["end"]["cash"] == pytest.approx(799.20)
    assert paired["turnover"] == paired["end"]["delta"] == 0


def test_terminal_snapshot_cannot_resolve_path_limit(engine_paths):
    base, stress = engine_paths
    engine, linear, _ = same_endpoint(base, stress)
    assert engine["end_delta"] == pytest.approx(linear["end_delta"])
    assert not engine["passes_50k_path_limit"] and linear["passes_50k_path_limit"]
    assert horizon(base, stress)[-1]["stress_delta"] == pytest.approx(
        engine["end_delta"]
    )
