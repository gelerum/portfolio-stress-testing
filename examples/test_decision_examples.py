"""Independent checks of the offline defense examples."""

import json
from datetime import date

import pytest
from engine_snapshot import SnapshotUnavailable
from hormuz_decision import SOURCE, fixture_archive, prepare, run
from ofz_curve_decision import TENORS, reprice
from simulation_engine import SimulationError


def test_hormuz_decision_and_session_sensitivity():
    report = run()
    scenarios = report["variants"]
    with_session = scenarios["three-day-starts-on-session"]
    assert with_session["shift_minus_hold"] == {"base_rub": 0, "stress_rub": 20_000, "delta_rub": 20_000}
    for key, expected in {"oil": 900_000, "oil-rebalanced": 920_000, "reserve": 975_000,
                          "diversified": 935_000}.items():
        path = with_session["runs"][key]["series"]
        assert path[-1]["stress_rub"] == pytest.approx(expected)
        assert path[-1]["base_rub"] == pytest.approx(1_000_000)
    for variant in ("two-day-between-sessions", "zero-shock"):
        assert all(point["delta_rub"] == 0 for run in scenarios[variant]["runs"].values()
                   for point in run["series"])
    assert {series["source"] for series in json.loads(prepare()[-1])["series"].values()} == {
        SOURCE, "Market Data returns: " + SOURCE,
    }


def test_hormuz_missing_series_blocks_preflight(monkeypatch):
    import hormuz_decision

    archive = fixture_archive()
    del archive["series"]["moex.close.GAZP"]
    monkeypatch.setattr(hormuz_decision, "fixture_archive", lambda: archive)
    with pytest.raises(SnapshotUnavailable):
        prepare()


def test_ofz_same_capital_zero_shock_and_direction():
    curve = dict.fromkeys(TENORS, 10.0)
    cutoff = "2024-02-08T00:00:00Z"
    snapshot = json.dumps({"schema_version": "1", "version": "test", "cutoff": cutoff, "series": {}}).encode()
    assert all(row["stress_rub"] == 1_000_000
               for row in reprice(curve, dict.fromkeys(TENORS, 0), cutoff, snapshot).values())
    for bp, sign in ((100, -1), (-100, 1)):
        result = reprice(curve, dict.fromkeys(TENORS, bp), cutoff, snapshot)
        hold, short = result["hold-10y"], result["shorten-to-2y"]
        assert 0 < sign * short["delta_rub"] < sign * hold["delta_rub"]
        assert hold["delta_rub"] == pytest.approx(1_000_000 * ((1.10 / (1.10 + bp / 10_000)) ** 10 - 1))
    front = reprice(curve, {"2y": 150, "5y": 75, "10y": 0}, cutoff, snapshot)
    assert front["hold-10y"]["delta_rub"] == 0
    assert front["shorten-to-2y"]["delta_rub"] < 0
    with pytest.raises(SimulationError):
        reprice(curve, dict.fromkeys(TENORS, -501), cutoff, snapshot)


def test_ofz_rejects_mixed_curve_dates(monkeypatch):
    import ofz_curve_decision

    inputs = {tenor: {"day": f"2024-02-0{i}", "value": 10} for i, tenor in enumerate(("2y", "5y", "10y"), 1)}
    monkeypatch.setattr(ofz_curve_decision, "prepare_engine_inputs", lambda *a, **k: (b"", inputs))
    with pytest.raises(ValueError, match="same observation date"):
        ofz_curve_decision.run(date(2024, 2, 8))
