import json

import pytest
from export_catalog import CATALOG, build_catalog
from hormuz_fixture import market_fixture
from review_policy import MODULE_ROLES, REVIEW_POLICY, SUITES, review_plan
from scenario_runner import LIBRARY, load_suite, pinned_modules, run_suite
from simulation_engine import SimulationError, simulate
from simulation_engine.documents import read_module

BASE = LIBRARY
BASE_SUITES = sorted(key for key in SUITES if key[0].startswith("base_"))


def definition(path):
    return read_module(path.read_bytes()).definition.model_dump(mode="json", exclude_unset=True)


@pytest.mark.parametrize("key", BASE_SUITES, ids=[key[0] for key in BASE_SUITES])
def test_versioned_suite(key):
    path = SUITES[key]
    suite, _ = load_suite(path)
    target = suite.get("target", suite["id"])
    version = suite.get("target_version", suite["version"])
    report = run_suite((BASE / f"{target}.v{version}.yaml").read_bytes(), path)
    assert report["passed"], [case for case in report["cases"] if not case["passed"]]


def test_ofz_review_rejects_wrong_pricing_formulas():
    raw = (BASE / "ofz_zero_coupon.v1.yaml").read_bytes()
    (suite,) = REVIEW_POLICY["ofz_zero_coupon"]
    assert run_suite(raw, suite)["passed"]
    for old, new, count, case in (
        (b"value: 10000, unit: bp", b"value: 100, unit: bp", 1, "one_year_redeems_1100_rub_after_up_shock"),
        (b"op: power", b"op: multiply", 1, "two_year_redeems_1210_rub_after_down_shock"),
        (b"op: current, name: ofz_yield_pct", b"op: literal, value: 0, unit: pct", 2,
         "long_maturity_distinguishes_starting_yield"),
    ):
        assert raw.count(old) == count
        report = run_suite(raw.replace(old, new), suite)
        rejected = next(row for row in report["cases"] if row["name"] == case)
        assert "series" in rejected["actual"] and not rejected["passed"]


def test_fixed_bond_review_rejects_wrong_discount_and_cashflow():
    raw = (BASE / "fixed_bond_two_flows.v1.yaml").read_bytes()
    (suite,) = REVIEW_POLICY["fixed_bond_two_flows"]
    report = run_suite(raw, suite)
    assert report["passed"]
    negative = next(row for row in report["cases"] if row["name"] == "negative_shock_raises_price_at_fixed_cashflows")
    assert negative["field"] == "bond_dirty_price_rub"
    for wrong in (
        raw.replace(b"value: 10000, unit: bp", b"value: 1000, unit: bp"),
        raw.replace(b"name: bond_flow_2_years", b"name: bond_flow_1_years"),
        raw.replace(b"op: current, name: bond_flow_1_rub", b"op: literal, value: 0, unit: RUB"),
        raw.replace(b"op: current, name: bond_quantity", b"op: literal, value: 2"),
    ):
        report = run_suite(wrong, suite)
        assert not report["passed"]
        assert any(not row["passed"] and "series" in row["actual"] for row in report["cases"])


def test_bond_coupon_cash_review_rejects_double_counted_coupon():
    raw = (BASE / "bond_coupon_cash.v1.yaml").read_bytes()
    (suite,) = REVIEW_POLICY["bond_coupon_cash"]
    assert run_suite(raw, suite)["passed"]
    wrong = raw.replace(b"op: current, name: bond_quantity", b"op: literal, value: 6")
    report = run_suite(wrong, suite)
    parity = next(row for row in report["cases"] if row["name"] == "coupon_exactly_offsets_equal_dirty_mark_drop")
    assert not parity["passed"] and "series" in parity["actual"]


def test_bond_recovery_review_rejects_recovering_from_dirty_mark():
    raw = (BASE / "bond_default_recovery.v1.yaml").read_bytes()
    (suite,) = REVIEW_POLICY["bond_default_recovery"]
    assert run_suite(raw, suite)["passed"]
    report = run_suite(raw.replace(b"name: bond_outstanding_rub", b"name: bond_dirty_price_rub"), suite)
    assert not report["passed"]
    assert any(not row["passed"] and "series" in row["actual"] for row in report["cases"])


def test_all_library_modules_have_role_review_policy():
    files = list(BASE.glob("*.v*.yaml"))
    assert files
    for path in files:
        module = read_module(path.read_bytes())
        _, _, checks = review_plan(module.id)
        assert len({check.event_id for check in checks}) >= 2, module.id


def test_planner_catalog_matches_the_latest_module_bytes_and_contracts():
    catalog = json.loads(CATALOG.read_bytes())
    assert catalog == build_catalog()
    modules = {entry["id"]: entry for entry in catalog["modules"]}
    assert modules.keys() == MODULE_ROLES.keys()
    assert all((CATALOG.parent / entry["file"]).parent == LIBRARY for entry in modules.values())
    assert modules["oil_price"]["required_suites"] == [{"id": "hormuz_oil_price", "version": 4}]
    for name in ("equity_price_level", "lending_rate_sensitivity"):
        entry = modules[name]
        assert entry["parameterized_component_review"]
        _, _, checks = review_plan(name)
        assert [SUITES[ref["id"], ref["version"]] for ref in entry["required_suites"]] == [
            check.suite for check in checks
        ]


def test_coffee_counts_each_territory_once():
    suite, snapshot = load_suite(SUITES["base_coffee_chain", 2])
    spec = suite["specification"]
    spec["modules"] = pinned_modules(suite["dependencies"])
    spec["modules"]["base_coffee_price"] = definition(BASE / "base_coffee_price.v1.yaml")
    # Give every territory production and a distinct loss, including Russia and the residual.
    regions = ("europe_ex_russia", "asia", "americas", "africa", "russia", "other_regions")
    for i, region in enumerate(regions, start=1):
        snapshot["series"]["ref_coffee_harvest_" + region]["rows"][0]["value"] = 100 * i
        spec["drivers"]["coffee_loss_fraction_" + region] = {"default": i / 10}
    result = simulate(json.dumps(spec).encode(), json.dumps(snapshot).encode())
    values = result.days[0].values
    assert values["coffee_world_harvest"] == 2100
    assert values["coffee_harvest_shortfall"] == pytest.approx(910)
    assert values["coffee_composite_cents_per_lb"] == pytest.approx(200 * (1 + 2 * 910 / 2100))


def test_legacy_europe_aggregate_is_rejected_by_new_geography():
    suite, snapshot = load_suite(SUITES["base_wheat_harvest", 1])
    spec = suite["specification"]
    spec["modules"] = {"base_wheat_harvest": definition(BASE / "base_wheat_harvest.v1.yaml")}
    europe = snapshot["series"]["ref_wheat_harvest_europe_ex_russia"]
    europe["dataset"] = "asof.fao.wheat.europe"
    with pytest.raises(SimulationError) as exc:
        simulate(json.dumps(spec).encode(), json.dumps(snapshot).encode())
    assert exc.value.code == "dataset_mismatch"


@pytest.mark.parametrize(("inputs", "error"), [
    ("missing_residual", "snapshot_fields"), ("zero_world_output", "out_of_range"),
    ("zero_regional_output", None),
])
def test_supply_link_requires_complete_positive_world_total(inputs, error):
    suite, snapshot = load_suite(SUITES["base_nickel_supply_impact", 1])
    spec = suite["specification"]
    spec["modules"] = pinned_modules(suite["dependencies"])
    spec["modules"][suite["id"]] = definition(BASE / "base_nickel_supply_impact.v1.yaml")
    series = snapshot["series"]
    if inputs == "missing_residual":
        del series["ref_mined_nickel_other_regions"]
    elif inputs == "zero_world_output":
        for name, entry in series.items():
            if name.startswith("ref_mined_nickel_"):
                entry["rows"][0]["value"] = 0
    else:
        series["ref_mined_nickel_russia"]["rows"][0]["value"] = 0
        spec["drivers"]["nickel_output_change_russia"]["default"] = -1
    if error:
        with pytest.raises(SimulationError) as exc:
            simulate(json.dumps(spec).encode(), json.dumps(snapshot).encode())
        assert exc.value.code == error
    else:
        result = simulate(json.dumps(spec).encode(), json.dumps(snapshot).encode())
        assert result.days[0].values["nickel_world_output"] == 800
        assert result.days[0].values["nickel_world_output_delta"] == 0
        assert result.days[0].values["nickel_usd_per_t"] == 15000


@pytest.mark.parametrize(("change", "code"), [
    ("missing_region", "snapshot_fields"),
    ("late_revision", "look_ahead"),
    ("zero_gdp", "out_of_range"),
])
def test_military_chain_rejects_invalid_snapshot(change, code):
    suite, snapshot = load_suite(SUITES["base_military_chain", 1])
    spec = suite["specification"]
    spec["modules"] = pinned_modules(suite["dependencies"])
    spec["modules"][suite["target"]] = definition(BASE / "base_military_gdp_share.v1.yaml")
    series = snapshot["series"]
    gdp = series["ref_nominal_gdp_asia"]["rows"][0]
    if change == "missing_region":
        del series["ref_military_spending_asia"]
    elif change == "late_revision":
        gdp["available_at"] = "2025-03-02T10:00:00Z"
    else:
        gdp["value"] = 0
    with pytest.raises(SimulationError) as exc:
        simulate(json.dumps(spec).encode(), json.dumps(snapshot).encode())
    assert exc.value.code == code


def test_brent_anchor_supplies_hormuz_price():
    spec, snapshot = market_fixture("oil_price")
    brent, brent_snapshot = load_suite(SUITES["base_brent", 1])
    spec["observed"].update(brent["specification"]["observed"])
    del spec["drivers"]["base_brent_usd"]
    series = brent_snapshot["series"]["ref_base_brent_usd"]
    series["rows"][0].update(day="2026-02-25", available_at="2026-02-25T18:00:00Z")
    snapshot["series"]["ref_base_brent_usd"] = series
    spec["modules"] = {
        "base_brent": definition(BASE / "base_brent.v1.yaml"),
        "oil_supply": definition(LIBRARY / "oil_supply.v1.yaml"),
        "oil_price": definition(LIBRARY / "oil_price.v4.yaml"),
    }
    result = simulate(json.dumps(spec).encode(), json.dumps(snapshot).encode())
    assert [d.values["brent_usd"] for d in result.days] == pytest.approx([80, 100, 100, 100, 80])
