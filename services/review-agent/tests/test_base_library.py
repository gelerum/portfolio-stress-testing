import json

import pytest
from simulation_engine import SimulationError, simulate
from simulation_engine.documents import read_module

from hormuz_fixture import market_fixture
from export_catalog import build_catalog
from scenario_runner import LIBRARY, load_suite, pinned_modules, run_suite
from review_policy import SUITES


BASE = LIBRARY.parent / "base"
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


def test_all_basic_modules_have_a_review_suite():
    files = list(BASE.glob("*.v*.yaml"))
    assert files
    for path in files:
        module = read_module(path.read_bytes())
        assert (module.id, module.version) in SUITES


def test_planner_catalog_matches_the_latest_module_bytes_and_contracts():
    assert json.loads((BASE / "catalog.json").read_bytes()) == build_catalog()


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
