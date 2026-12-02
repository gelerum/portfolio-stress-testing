"""Exercise the coffee or Hormuz scenario through SimulationService and the local Registry."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import grpc
from regional_fixture import regional_fixture
from scenario_runner import LIBRARY, load_suite

registry_pb = grpc.protos("module_registry/v1/registry.proto")
simulation_pb, simulation_rpc = grpc.protos_and_services("simulation_service/v1/simulation.proto")


def run():
    catalog = json.loads(Path("/catalog/modules.json").read_bytes())
    entries = {item["id"]: item for item in catalog["modules"]}
    suite = json.loads(Path("scenarios/base-coffee-chain/v2/suite.json").read_bytes())
    dependencies = {item["id"]: item for item in suite["dependencies"]}
    refs = []
    for name in [*dependencies, suite["target"]]:
        item = entries[name]
        if name in dependencies and any(item[key] != dependencies[name][key] for key in ("version", "sha256")):
            raise ValueError(f"{name} differs from the tested combination")
        if name == suite["target"] and item["version"] != suite["target_version"]:
            raise ValueError("the catalog needs a matching coffee chain suite")
        refs.append(registry_pb.ModuleRef(id=name, version=item["version"], sha256=bytes.fromhex(item["sha256"])))
    spec, snapshot = regional_fixture(suite)
    result = simulate_registered(spec, snapshot, refs)
    for case in suite["cases"]:
        actual = numeric_series(result, case["field"])
        if actual != case["expected"]["series"]:
            raise ValueError(f"{case['field']}: {actual}")
    return {**run_summary(result, refs),
            "coffee_cents_per_lb": numeric_series(result, "coffee_composite_cents_per_lb")}


def simulate_registered(spec, snapshot, refs):
    request = simulation_pb.RunRequest(run_id=str(uuid4()), modules=refs,
        scenario_yaml=json.dumps(spec).encode(), snapshot_json=json.dumps(snapshot).encode())
    target = os.getenv("SIMULATION_TARGET", "simulation-service:50052")
    metadata = (("authorization", "Bearer " + os.environ["SIMULATION_AGENT_TOKEN"]),)
    with grpc.insecure_channel(target) as channel:
        result = simulation_rpc.SimulationServiceStub(channel).Run(
            request, metadata=metadata, timeout=30, wait_for_ready=True)
    if result.run_id != request.run_id or result.snapshot_sha256 != hashlib.sha256(request.snapshot_json).hexdigest():
        raise ValueError("response does not match the run and its snapshot")
    return result


def numeric_series(result, field):
    actual = {}
    for day in result.days:
        if field not in day.values or day.values[field].WhichOneof("value") != "number":
            raise ValueError(f"missing numeric field {field} on {day.day}")
        actual[day.day] = day.values[field].number
    return actual


def run_summary(result, refs):
    return {"run_id": result.run_id, "specification_sha256": result.specification_sha256,
            "snapshot_sha256": result.snapshot_sha256, "modules": [ref.id for ref in refs]}


def run_hormuz():
    portfolio, snapshot = load_suite(Path("scenarios/hormuz-portfolio/v3/suite.json"))
    demand, _ = load_suite(Path("scenarios/hormuz-oil-demand/v2/suite.json"))
    spec = portfolio["specification"]
    spec["fields"].update(demand["specification"]["fields"])
    spec["drivers"].update(demand["specification"]["drivers"])
    refs = []
    for item in portfolio["dependencies"]:
        refs.append(registry_pb.ModuleRef(id=item["id"], version=item["version"],
                                                    sha256=bytes.fromhex(item["sha256"])))
    for name, version in (("oil_demand", 3), ("portfolio", 3)):
        raw = (LIBRARY / f"{name}.v{version}.yaml").read_bytes()
        refs.append(registry_pb.ModuleRef(id=name, version=version, sha256=hashlib.sha256(raw).digest()))
    result = simulate_registered(spec, snapshot, refs)
    series = {}
    for suite, field in ((demand, "brent_usd"), (demand, "modeled_oil_demand"), (portfolio, "portfolio_rub")):
        expected = next(case["expected"]["series"] for case in suite["cases"] if case.get("field") == field)
        series[field] = numeric_series(result, field)
        if series[field] != expected:
            raise ValueError(f"{field}: {series[field]}")
    return {**run_summary(result, refs), **series}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=["coffee", "hormuz"], default="coffee")
    print(json.dumps(run_hormuz() if parser.parse_args().scenario == "hormuz" else run(), indent=2))
