import hashlib
import json

import pytest
from hormuz_fixture import market_fixture
from review_policy import SUITES
from scenario_runner import LIBRARY, load_suite, pinned_modules, run_suite
from scenario_scoring import score_case
from server import failure_reason
from simulation_engine import SimulationError, simulate
from simulation_engine.documents import read_module


@pytest.mark.parametrize(("name","version"), [("oil_supply",1), ("oil_price",4), ("oil_demand",2),
                                              ("asset_response",1), ("portfolio",1)])
def test_library_market_scenario(name, version):
    report = run_suite((LIBRARY / f"{name}.v{version}.yaml").read_bytes(), SUITES[("hormuz_" + name, 1)])
    checks = [case for case in report["cases"] if "standalone_specification" not in case]
    assert checks and all(case["passed"] for case in checks), checks


@pytest.mark.parametrize(("name", "version", "failed"), [
    ("oil_price", 3, ["small_daily_change", "true_price_exceeds_binary64"]),
    ("oil_price", 4, ["true_price_exceeds_binary64"]),
    ("oil_demand", 2, ["nearby_prices_high_elasticity"]),
    ("portfolio", 1, ["offsetting_signed_holdings"]),
])
def test_numeric_regressions(name, version, failed):
    report = run_suite((LIBRARY / f"{name}.v{version}.yaml").read_bytes(), SUITES[("hormuz_" + name, 1)])
    assert [case["name"] for case in report["cases"] if not case["passed"]] == failed


def test_price_reacts_to_dependency_and_detects_wrong_exponent():
    raw = (LIBRARY / "oil_price.v1.yaml").read_bytes()
    raw = raw.replace(b"value: -1}", b"value: 1}")
    report = run_suite(raw, SUITES[("hormuz_oil_price", 1)])
    assert report["dependencies"][0]["id"] == "oil_supply"
    assert not report["passed"]
    price = next(row for row in report["cases"] if row["name"] == "brent_usd")
    assert price["actual"]["series"]["2026-02-27"] == 64


def test_v1_reproduces_intermediate_overflow():
    report = run_suite((LIBRARY / "oil_price.v1.yaml").read_bytes(), SUITES[("hormuz_oil_price", 1)])
    failures = [row for row in report["cases"] if not row["passed"]]
    assert [row["name"] for row in failures] == ["finite_price_with_large_multiplier", "small_daily_change"]
    assert failures[0]["actual"] == {"error": "numeric_domain"}


def test_v2_reproduces_false_negative_return():
    report = run_suite((LIBRARY / "oil_price.v2.yaml").read_bytes(), SUITES[("hormuz_oil_price", 1)])
    failures = [row for row in report["cases"] if not row["passed"]]
    assert [row["name"] for row in failures] == ["near_unity_preserves_price", "small_daily_change", "true_price_exceeds_binary64"]
    assert failures[0]["actual"]["series"]["2026-02-26"] < 0


def test_demand_v1_overflows_before_applying_elasticity():
    report = run_suite((LIBRARY / "oil_demand.v1.yaml").read_bytes(), SUITES[("hormuz_oil_demand", 1)])
    failures = [row for row in report["cases"] if not row["passed"]]
    assert len(failures) == 1
    assert failures[0]["name"] == "finite_demand_with_extreme_price_ratio"
    assert failures[0]["actual"] == {"error": "numeric_domain"}


def test_fixture_digest_is_verified(tmp_path, monkeypatch):
    import scenario_runner

    dependency = "oil_supply.v1.yaml"
    (tmp_path / dependency).write_bytes((LIBRARY / dependency).read_bytes() + b"\n")
    monkeypatch.setattr(scenario_runner, "LIBRARY", tmp_path)
    with pytest.raises(ValueError, match="digest mismatch"):
        run_suite((LIBRARY / "oil_price.v1.yaml").read_bytes(), SUITES[("hormuz_oil_price", 1)])


def test_report_points_to_real_difference():
    expected = {"series": {"day1": 0.25, "day2": -0.2}}
    actual = {"series": {"day1": 0.2500000000000001, "day2": 0.2}}
    result = {"name": "daily_return", "expected": expected, "actual": actual, **score_case(actual, expected)}
    assert "day2" in failure_reason([result])


@pytest.mark.parametrize(("name", "version", "suite_version"), [
    ("oil_supply", 1, 2), ("oil_price", 5, 3), ("oil_demand", 3, 2),
    ("asset_response", 2, 2), ("asset_response", 6, 2), ("asset_response", 6, 3),
    ("portfolio", 2, 2), ("portfolio", 3, 3),
])
def test_current_hormuz_suite(name, version, suite_version):
    raw = (LIBRARY / f"{name}.v{version}.yaml").read_bytes()
    report = run_suite(raw, SUITES["hormuz_" + name, suite_version])
    assert report["passed"], [case for case in report["cases"] if not case["passed"]]


def test_portfolio_review_preserves_signed_residual_in_daily_and_cumulative_pnl():
    suite = SUITES["hormuz_portfolio", 5]
    for version, total in ((3, 0), (4, 1)):
        report = run_suite((LIBRARY / f"portfolio.v{version}.yaml").read_bytes(), suite)
        checks = [row for row in report["cases"] if row["name"].startswith("preserves_signed_residual_")]
        assert len(checks) == 2
        assert all(row["actual"]["series"] == {"2026-02-26": total} for row in checks)
        assert report["passed"] is (version == 4)


def test_portfolio_valuations_preserve_residual_after_opposing_corrections():
    suite = SUITES["hormuz_portfolio", 6]
    for version, total in ((4, 0), (5, 1e-10)):
        report = run_suite((LIBRARY / f"portfolio.v{version}.yaml").read_bytes(), suite)
        checks = [row for row in report["cases"] if row["name"].startswith("opposing_corrections_")]
        assert len(checks) == 2
        assert all(row["actual"]["series"] == {"2026-02-26": total} for row in checks)
        assert report["passed"] is (version == 5)


def test_asset_response_rejects_nonrepresentable_return_before_dividing_market_values():
    suite, snapshot = load_suite(SUITES["hormuz_asset_response", 3])
    spec = suite["specification"]
    spec["modules"] = pinned_modules(suite["dependencies"])
    spec["initial"]["last_traded_brent_usd"] = [5e-324]
    for version, path_end in ((2, "brent_return_applied_to_stocks"),
                              (6, "brent_return_applied_to_stocks.args.2")):
        raw = (LIBRARY / f"asset_response.v{version}.yaml").read_bytes()
        spec["modules"]["asset_response"] = read_module(raw).definition.model_dump(mode="json", exclude_unset=True)
        with pytest.raises(SimulationError) as error:
            simulate(json.dumps(spec).encode(), json.dumps(snapshot).encode())
        assert error.value.code == "numeric_domain"
        assert error.value.location.endswith(path_end)


def test_oil_supply_v2_accepts_new_module_version_but_rejects_wrong_formula():
    suite_path = SUITES["hormuz_oil_supply", 2]
    raw = (LIBRARY / "oil_supply.v1.yaml").read_bytes().replace(b"version: 1\n", b"version: 2\n", 1)
    report = run_suite(raw, suite_path)
    assert report["passed"] and report["module"]["version"] == 2
    assert report["suite_sha256"] == hashlib.sha256(suite_path.read_bytes()).hexdigest()
    snapshot_sha256 = hashlib.sha256(suite_path.with_name("snapshot.json").read_bytes()).hexdigest()
    assert report["cases"][0]["snapshot_sha256"] == snapshot_sha256
    assert report["cases"][-1]["snapshot_sha256"] != snapshot_sha256

    wrong = raw.replace(b"value: 0, unit:", b"value: 5, unit:", 1)
    report = run_suite(wrong, suite_path)
    case = next(row for row in report["cases"] if row["name"] == "available_supply_tracks_loss")
    assert not report["passed"] and not case["passed"]
    assert case["expected"]["series"]["2026-02-27"] == 80
    assert case["actual"]["series"]["2026-02-27"] == 85


def test_oil_supply_v2_rejects_changed_snapshot(tmp_path):
    suite = SUITES["hormuz_oil_supply", 2]
    raw = (LIBRARY / "oil_supply.v1.yaml").read_bytes()
    (tmp_path / suite.name).write_bytes(suite.read_bytes())
    snapshot = suite.with_name("snapshot.json")
    (tmp_path / snapshot.name).write_bytes(snapshot.read_bytes().replace(b'"value": 20', b'"value": 21'))
    with pytest.raises(ValueError, match="snapshot digest mismatch"):
        run_suite(raw, tmp_path / suite.name)


@pytest.mark.parametrize("versions", [(1, 4, 2, 1, 1), (1, 5, 3, 2, 3)])
def test_five_modules_on_one_snapshot(versions):
    suite, snapshot = load_suite(SUITES["hormuz_portfolio", versions[-1]])
    spec = suite["specification"]
    demand_spec, _ = market_fixture("oil_demand")
    for name in ("world_baseline_consumption", "modeled_oil_demand"):
        spec["fields"][name] = demand_spec["fields"][name]
    spec["drivers"]["world_baseline_consumption"] = demand_spec["drivers"]["world_baseline_consumption"]
    spec["modules"] = {}
    for name, version in zip(("oil_supply", "oil_price", "oil_demand", "asset_response", "portfolio"), versions):
        module = read_module((LIBRARY / f"{name}.v{version}.yaml").read_bytes())
        spec["modules"][name] = module.definition.model_dump(mode="json", exclude_unset=True)
    result = simulate(json.dumps(spec).encode(), json.dumps(snapshot).encode())
    assert [d.values["modeled_oil_demand"] for d in result.days] == pytest.approx([100, 80, 80, 80, 100])
    assert [d.values["portfolio_rub"] for d in result.days] == pytest.approx([1060, 1520, 1520, 1520, 972])
