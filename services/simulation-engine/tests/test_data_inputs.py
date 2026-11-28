import json

import pytest

from simulation_engine import SimulationError, simulate
from simulation_engine.documents import read_module


def definition(dataset="eia.hormuz_oil_flow", unit="million_bbl/day"):
    return {
        "inputs": {"hormuz_flow": {"dataset": dataset, "kind": "number", "unit": unit}},
        "outputs": {"flow": {"op": "observed", "name": "hormuz_flow", "days": 1}},
    }


def encode(value):
    return json.dumps(value).encode()


def spec():
    field = {"kind": "number", "unit": "million_bbl/day"}
    return {
        "schema_version": "1",
        "timeline": {"start": "2026-02-28", "end": "2026-03-01"},
        "fields": {"flow": field},
        "observed": {"hormuz_flow": field},
        "modules": {"oil_supply": definition()},
    }


def snapshot(dataset="eia.hormuz_oil_flow"):
    return {
        "schema_version": "1",
        "version": "offline-test",
        "cutoff": "2026-02-28T00:00:00Z",
        "series": {
            "hormuz_flow": {
                "dataset": dataset,
                "source": "fixture",
                "unit": "million_bbl/day",
                "rows": [
                    {
                        "day": "2026-02-27",
                        "available_at": "2026-02-27T12:00:00Z",
                        "revision": "1",
                        "value": 20,
                    }
                ],
            }
        },
    }


def test_dataset_identity_and_exact_snapshot_are_distinct():
    result = simulate(encode(spec()), encode(snapshot()))
    assert [day.values["flow"] for day in result.days] == [20, 20]
    revised = snapshot()
    revised["version"] = "another-offline-test"
    new = simulate(result.specification_yaml, encode(revised))
    assert new.days == result.days
    assert new.snapshot_sha256 != result.snapshot_sha256


@pytest.mark.parametrize("dataset", ["eia.world_oil", None])
def test_missing_or_wrong_dataset_rejected_even_with_matching_units(dataset):
    with pytest.raises(SimulationError, match="dataset_mismatch"):
        simulate(encode(spec()), encode(snapshot(dataset)))


def test_declared_input_units_checked_before_snapshot_loading():
    model = spec()
    model["modules"]["oil_supply"] = definition(unit="bbl/day")
    with pytest.raises(SimulationError, match="type_mismatch.*inputs.hormuz_flow"):
        simulate(encode(model), b"")


def test_conflicting_alias_requirements_rejected():
    model = spec()
    other = definition(dataset="eia.world_oil")
    other["outputs"]["other_flow"] = other["outputs"].pop("flow")
    model["fields"]["other_flow"] = model["fields"]["flow"]
    model["modules"]["other"] = other
    with pytest.raises(SimulationError, match="dataset_conflict"):
        simulate(encode(model), b"")


def test_hormuz_shock_changes_supply_and_brent_offline():
    model = spec()
    model["timeline"] = {"start": "2026-02-28", "end": "2026-03-02"}
    unit = "million_bbl/day"
    model["fields"].update(
        {
            "world_supply": {"kind": "number", "unit": unit},
            "closure": {"kind": "bool"},
            "available_supply": {"kind": "number", "unit": unit, "minimum": 0},
            "brent": {"kind": "number", "unit": "USD/bbl"},
        }
    )
    model["drivers"] = {
        "world_supply": {"default": 100},
        "closure": {
            "default": False,
            "periods": [{"start": "2026-02-28", "end": "2026-03-01", "value": True}],
        },
    }
    model["reducers"] = {
        "available_supply": {"mode": "baseline", "base": {"op": "current", "name": "world_supply"}},
    }
    model["modules"]["oil_supply"]["contributions"] = {
        "available_supply": {
            "kind": "absolute",
            "value": {
                "op": "if",
                "args": [
                    {"op": "current", "name": "closure"},
                    {"op": "negate", "args": [{"op": "current", "name": "flow"}]},
                    {"op": "literal", "value": 0, "unit": unit},
                ],
            },
        },
    }
    model["modules"]["oil_price"] = {
        "outputs": {
            "brent": {
                "op": "multiply",
                "args": [
                    {"op": "literal", "value": 64, "unit": "USD/bbl"},
                    {
                        "op": "power",
                        "args": [
                            {
                                "op": "divide",
                                "args": [
                                    {"op": "current", "name": "available_supply"},
                                    {"op": "current", "name": "world_supply"},
                                ],
                            },
                            {"op": "literal", "value": -2},  # -1 / demand elasticity (0.5)
                        ],
                    },
                ],
            }
        }
    }
    result = simulate(encode(model), encode(snapshot()))
    assert [d.values["available_supply"] for d in result.days] == [80, 80, 100]
    assert [d.values["brent"] for d in result.days] == pytest.approx([100, 100, 64])
    with pytest.raises(SimulationError, match="snapshot_fields.*hormuz_flow"):
        simulate(encode(model), encode({**snapshot(), "series": {}}))
    with pytest.raises(SimulationError, match="dataset_mismatch"):
        simulate(encode(model), encode(snapshot("eia.world_oil")))


def test_registry_form_requires_declarations_for_observed_regression_series():
    module = definition()
    ref = {"observed": "hormuz_flow"}
    module["outputs"]["flow"] = {
        "op": "linear_regression",
        "target": ref,
        "features": [ref],
        "predict": [{"op": "literal", "value": 1, "unit": "million_bbl/day"}],
        "fit": {"start": "2026-01-01", "min_samples": 5},
    }
    document = {"schema_version": "1", "id": "oil_supply", "version": 1, "definition": module}
    assert read_module(encode(document)).definition.external_references() == {"hormuz_flow"}
    module["inputs"] = {}
    with pytest.raises(SimulationError, match="inputs must match observed references"):
        read_module(encode(document))
    del module["inputs"]
    with pytest.raises(SimulationError, match="must declare external inputs"):
        read_module(encode(document))
