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

LIBRARY = Path(__file__).resolve().parents[1] / "module-registry/modules/base"


def load_suite(path):
    return _load_suite(path.read_bytes())


def _load_suite(raw):
    suite = json.loads(raw)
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
        # Old fixture metadata may include a `library` label; identity is id/version/digest only.
        raw = (LIBRARY / f"{name}.v{version}.yaml").read_bytes()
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
    return run_suite_bytes(raw, suite_path.read_bytes(), suite_dir=suite_path.parent)


def run_suite_bytes(raw: bytes, suite_bytes: bytes, *, suite_dir: Path | None = None) -> dict:
    suite, fixture_snapshot = _load_suite(suite_bytes)

    def fixture_file(name):
        if suite_dir is None:
            raise ValueError("generated suites cannot reference files")
        return (suite_dir / name).read_bytes()
    if not suite["cases"]:
        raise ValueError("suite must contain at least one case")
    default_snapshot = json.dumps(fixture_snapshot).encode() if fixture_snapshot is not None else None
    if pinned_snapshot := suite.get("snapshot"):
        default_snapshot = fixture_file(pinned_snapshot["file"])
        if hashlib.sha256(default_snapshot).hexdigest() != pinned_snapshot["sha256"]:
            raise ValueError("fixture snapshot digest mismatch")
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
            snapshot = (default_snapshot if snapshot_file is None
                        else fixture_file(snapshot_file))
            if snapshot is None:
                raise ValueError("missing case snapshot")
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
                case_spec = json.loads(fixture_file(isolated_spec))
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
                simulation = simulate(spec_bytes, snapshot)
            except SimulationError as exc:
                simulation = exc
            simulations[key] = (simulation, hashlib.sha256(spec_bytes).hexdigest(),
                                hashlib.sha256(snapshot).hexdigest())
        simulation, specification_sha256, snapshot_sha256 = simulations[key]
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
        if "series" in expected:
            check["field"] = case["field"]
        if overrides:
            check["driver_values"] = overrides
        if observations:
            check["observation_values"] = observations
        if initials:
            check["initial_values"] = initials
        if isolated_spec:
            check["standalone_specification"] = isolated_spec
        check.update(specification_sha256=specification_sha256, snapshot_sha256=snapshot_sha256)
        results.append(check)
    return {"suite": suite["id"], "version": suite["version"],
            "suite_sha256": hashlib.sha256(suite_bytes).hexdigest(),
            "module": {"id": module.id, "version": module.version, "sha256": hashlib.sha256(raw).hexdigest()},
            "dependencies": refs, "cases": results, "passed": all(row["passed"] for row in results)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module", type=Path, help="standalone YAML module")
    parser.add_argument("suite", type=Path, nargs="?", help="explicit versioned suite JSON for diagnostics")
    args = parser.parse_args()
    raw = args.module.read_bytes()
    if args.suite is not None:
        report = run_suite(raw, args.suite)
    else:
        from review_policy import POLICY_SHA256, REVIEW_POLICY

        role = read_module(raw).id
        paths = REVIEW_POLICY.get(role)
        if not paths:
            parser.error(f"no approved test suites for {role}")
        reports = [run_suite(raw, path) for path in paths]
        report = {"role": role, "policy_sha256": POLICY_SHA256, "suites": reports,
                  "passed": all(suite["passed"] for suite in reports)}
    print(json.dumps(report, indent=2, ensure_ascii=False))
    raise SystemExit(0 if report["passed"] else 1)
