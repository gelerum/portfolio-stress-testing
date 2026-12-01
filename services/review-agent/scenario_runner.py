"""Execute a versioned scenario suite against the exact bytes of a module draft."""
import argparse
import hashlib
import json
import math
from pathlib import Path

from simulation_engine import SimulationError, simulate
from simulation_engine.documents import read_module
from hormuz_fixture import market_fixture
from regional_fixture import regional_fixture

LIBRARY = Path(__file__).resolve().parents[1] / "module-registry/modules/hormuz"


def load_suite(path):
    suite = json.loads(path.read_bytes())
    snapshot = None
    if suite.get("fixture") in ("hormuz_market_v1", "hormuz_market_v2", "hormuz_market_v3"):
        suite["specification"], snapshot = market_fixture(suite["target"])
        if suite["fixture"] in ("hormuz_market_v2", "hormuz_market_v3"):
            suite["specification"]["fields"]["supply_ratio"]["maximum"] = 100
        if suite["fixture"] == "hormuz_market_v3":
            suite["specification"]["initial"].pop("portfolio_rub", None)
    if suite.get("fixture") == "regional_asof_v1":
        suite["specification"], snapshot = regional_fixture(suite)
    if "additional_fields" in suite:
        suite["specification"]["fields"].update(suite["additional_fields"])
    return suite, snapshot


def pinned_modules(refs):
    modules = {}
    for ref in refs:
        name, version = ref["id"], ref["version"]
        directory = {"hormuz": LIBRARY, "base": LIBRARY.parent / "base"}[ref.get("library", "hormuz")]
        raw = (directory / f"{name}.v{version}.yaml").read_bytes()
        if hashlib.sha256(raw).hexdigest() != ref["sha256"]:
            raise ValueError(f"fixture dependency digest mismatch: {name} v{version}")
        doc = read_module(raw)
        if (doc.id, doc.version) != (name, version) or name in modules:
            raise ValueError("fixture dependency identity mismatch")
        modules[name] = doc.definition.model_dump(mode="json", exclude_unset=True)
    return modules


def value_matches(got, want):
    if type(want) is bool:
        return got is want
    return (type(want) in (int, float) and type(got) in (int, float)
            and math.isclose(got, want, rel_tol=1e-12, abs_tol=1e-12))


def matches(actual, expected):
    if "series" not in expected or actual.keys() != expected.keys():
        return actual == expected
    a, e = actual["series"], expected["series"]
    if a.keys() != e.keys():
        return False
    return all(value_matches(a[day], want) for day, want in e.items())


def run_suite(raw: bytes, suite_path: Path) -> dict:
    suite, fixture_snapshot = load_suite(suite_path)
    if not suite["cases"]:
        raise ValueError("suite must contain at least one case")
    module = read_module(raw)
    spec = dict(suite["specification"])
    refs = suite.get("dependencies", [])
    spec["modules"] = pinned_modules(refs)
    if module.id in spec["modules"]:
        raise ValueError("draft collides with pinned dependency")
    spec["modules"][module.id] = module.definition.model_dump(mode="json", exclude_unset=True)
    results = []
    simulations = {}
    for case in suite["cases"]:
        snapshot_file = case.get("snapshot")
        overrides = case.get("driver_values", {})
        observations = case.get("observation_values", {})
        initials = case.get("initial_values", {})
        isolated_spec = case.get("standalone_specification")
        key = (snapshot_file, tuple(sorted(overrides.items())), tuple(sorted(observations.items())),
               json.dumps(initials, sort_keys=True), isolated_spec)
        if key not in simulations:
            if snapshot_file is None and fixture_snapshot is None:
                raise ValueError("missing case snapshot")
            snapshot = (json.dumps(fixture_snapshot).encode() if snapshot_file is None
                        else (suite_path.parent / snapshot_file).read_bytes())
            if observations:
                updated = json.loads(snapshot)
                for name, value in observations.items():
                    rows = updated["series"][name]["rows"]
                    if len(rows) != 1:
                        raise ValueError(f"observation override needs one pinned row for {name}")
                    rows[0]["value"] = value
                snapshot = json.dumps(updated, allow_nan=False).encode()
            case_spec = dict(spec)
            if isolated_spec:
                case_spec = json.loads((suite_path.parent / isolated_spec).read_bytes())
                case_spec["fields"].update(suite.get("additional_fields", {}))
                case_spec["modules"] = {module.id: spec["modules"][module.id]}
            if initials:
                case_spec["initial"] = {**case_spec.get("initial", {}), **initials}
            if overrides:
                case_spec["drivers"] = dict(spec["drivers"])
                for name, value in overrides.items():
                    case_spec["drivers"][name] = dict(case_spec["drivers"][name], default=value)
            spec_bytes = json.dumps(case_spec, allow_nan=False).encode()
            try:
                simulations[key] = simulate(spec_bytes, snapshot)
            except SimulationError as exc:
                simulations[key] = exc
        simulation = simulations[key]
        expected = case["expected"]
        if set(expected) == {"series"} and expected["series"]:
            field = case["field"]
        elif set(expected) != {"error"} or not isinstance(expected["error"], str):
            raise ValueError("expected a nonempty dated series or an engine error code")
        if isinstance(simulation, SimulationError):
            actual = {"error": simulation.code}
        else:
            if "series" in expected:
                actual = {"series": {day.day: day.values.get(field) for day in simulation.days}}
            else:
                actual = {"completed": True}
        exact = case.get("exact", suite.get("fixture") is None)
        check = {"name": case["name"], "expected": expected, "actual": actual,
                 "exact": exact, "passed": actual == expected if exact else matches(actual, expected)}
        if overrides:
            check["driver_values"] = overrides
        if observations:
            check["observation_values"] = observations
        if initials:
            check["initial_values"] = initials
        if isolated_spec:
            check["standalone_specification"] = isolated_spec
        if not isinstance(simulation, SimulationError):
            check["specification_sha256"] = simulation.specification_sha256
            check["snapshot_sha256"] = simulation.snapshot_sha256
        results.append(check)
    return {"suite": suite["id"], "version": suite["version"],
            "module": {"id": module.id, "version": module.version, "sha256": hashlib.sha256(raw).hexdigest()},
            "dependencies": refs, "cases": results, "passed": all(row["passed"] for row in results)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module", type=Path, help="standalone YAML module")
    parser.add_argument("suite", type=Path, help="versioned suite JSON")
    args = parser.parse_args()
    report = run_suite(args.module.read_bytes(), args.suite)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    raise SystemExit(0 if report["passed"] else 1)
