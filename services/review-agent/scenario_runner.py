"""Execute a versioned scenario suite against the exact bytes of a module draft."""
import argparse
import hashlib
import json
import math
from pathlib import Path

from hormuz_fixture import market_fixture, producer_expansion_fixture
from price_level_policy import materialize_event
from regional_fixture import regional_fixture
from scenario_scoring import SCORING_POLICY, SCORING_SHA256, score_case
from simulation_engine import SimulationError, simulate
from simulation_engine.documents import read_module

LIBRARY = Path(__file__).resolve().parents[1] / "module-registry/modules/base"


def load_suite(path, *, definition=None):
    return load_suite_bytes(path.read_bytes(), definition=definition, suite_dir=path.parent)


def _regional_event(event, suite_dir):
    if suite_dir is None:
        raise ValueError("regional event needs a pinned fixture path")
    ref = event["fixture_base"]
    root = Path(__file__).resolve().with_name("scenarios")
    path = (suite_dir / ref["file"]).resolve()
    if not path.is_relative_to(root):
        raise ValueError("regional event fixture is outside the scenario repository")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != ref["sha256"]:
        raise ValueError("regional event fixture digest mismatch")
    base = json.loads(raw)
    if base.get("fixture") != "regional_asof_v1" or base.get("target", base["id"]) != event["target"]:
        raise ValueError("regional event fixture has the wrong role or format")
    for key, value in event.get("observations", {}).items():
        base["test_observations"][key]["value"] = value
    for key, value in event.get("drivers", {}).items():
        if set(value) - {"base", "stress"}:
            raise ValueError("regional event may only change driver values")
        base["test_drivers"][key].update(value)
    base.update(id=event["id"], version=event["version"], target=event["target"],
                contract=base["contract"] + " Event: " + event["contract"], cases=event["cases"])
    return base


def load_suite_bytes(raw, *, definition=None, suite_dir=None):
    suite = json.loads(raw)
    if suite.get("fixture") == "regional_event_v1":
        suite = _regional_event(suite, suite_dir)
    if suite.get("fixture") == "equity_event_v1":
        if definition is None:
            raise ValueError("equity event needs a module definition")
        suite = materialize_event(suite, definition)
        if suite is None:
            raise InvalidModuleContract("invalid equity module contract")
    snapshot = None
    if suite.get("fixture") == "driver_only_v1":
        spec = suite["specification"]
        if spec.get("observed") or spec.get("calibrations"):
            raise ValueError("driver-only fixture cannot declare observed or calibrated inputs")
        snapshot = {"schema_version": "1", "version": "driver-only-v1",
                    "cutoff": spec["timeline"]["start"] + "T00:00:00Z", "series": {}}
    if suite.get("fixture") in ("hormuz_market_v1", "hormuz_market_v2", "hormuz_market_v3"):
        suite["specification"], snapshot = market_fixture(suite["target"])
        if suite["fixture"] in ("hormuz_market_v2", "hormuz_market_v3"):
            suite["specification"]["fields"]["supply_ratio"]["maximum"] = 100
        if suite["fixture"] == "hormuz_market_v3":
            suite["specification"]["initial"].pop("portfolio_rub", None)
    if suite.get("fixture") == "producer_expansion_v1":
        suite["specification"], snapshot = producer_expansion_fixture(suite["target"])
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


def _baseline_spec(stress_spec, neutral_drivers):
    drivers = stress_spec["drivers"].copy()
    for name in neutral_drivers:
        driver = drivers.get(name)
        if not driver or not driver.get("periods"):
            raise ValueError(f"baseline driver {name} has no stress periods to clear")
        drivers[name] = {key: value for key, value in driver.items() if key != "periods"}
    return {**stress_spec, "drivers": drivers}


def _difference(stress, baseline):
    if type(stress) in (int, float) and type(baseline) in (int, float):
        delta = stress - baseline
        if math.isfinite(delta):
            return delta
    return None


def _effect_result(stress, baseline, field):
    for branch, result in (("stress", stress), ("baseline", baseline)):
        if isinstance(result, SimulationError):
            return {"error": result.code, "branch": branch}
    stressed = {day.day: day.values.get(field) for day in stress.days}
    neutral = {day.day: day.values.get(field) for day in baseline.days}
    if stressed.keys() != neutral.keys():
        return {"error": "effect_calendar_mismatch"}
    return {"series": {day: _difference(value, neutral[day]) for day, value in stressed.items()}}


def run_suite(raw: bytes, suite_path: Path, *, target: str | None = None) -> dict:
    return run_suite_bytes(raw, suite_path.read_bytes(), suite_dir=suite_path.parent, target=target)


def run_suite_bytes(raw: bytes, suite_bytes: bytes, *, suite_dir: Path | None = None,
                    target: str | None = None) -> dict:
    module = read_module(raw)
    definition = module.definition.model_dump(mode="json", exclude_unset=True)
    suite, fixture_snapshot = load_suite_bytes(suite_bytes, definition=definition, suite_dir=suite_dir)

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
    if target is not None and target != suite.get("target", suite["id"]):
        raise ValueError("review role does not match fixture target")
    slot = target or module.id
    spec = dict(suite["specification"])
    refs = suite.get("dependencies", [])
    spec["modules"] = pinned_modules(refs)
    if slot in spec["modules"]:
        raise ValueError("draft collides with pinned dependency")
    spec["modules"][slot] = definition
    results = []
    simulations, inputs = {}, {}

    def execute(key, specification, snapshot):
        if key not in simulations:
            spec_bytes = json.dumps(specification, allow_nan=False).encode()
            try:
                simulation = simulate(spec_bytes, snapshot)
            except SimulationError as exc:
                simulation = exc
            simulations[key] = (simulation, hashlib.sha256(spec_bytes).hexdigest())
        return simulations[key]

    for case in suite["cases"]:
        snapshot_file = case.get("snapshot")
        overrides = case.get("driver_values", {})
        observations = case.get("observation_values", {})
        initials = case.get("initial_values", {})
        isolated_spec = case.get("standalone_specification")
        key = (snapshot_file, tuple(sorted(overrides.items())), tuple(sorted(observations.items())),
               json.dumps(initials, sort_keys=True), isolated_spec)
        if key not in inputs:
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
                case_spec["modules"] = {slot: spec["modules"][slot]}
            if initials:
                case_spec["initial"] = {**case_spec.get("initial", {}), **initials}
            if overrides:
                case_spec["drivers"] = dict(case_spec["drivers"])
                for name, value in overrides.items():
                    case_spec["drivers"][name] = dict(case_spec["drivers"][name], default=value)
            inputs[key] = case_spec, snapshot, hashlib.sha256(snapshot).hexdigest()
        case_spec, snapshot, snapshot_sha256 = inputs[key]
        expected = case["expected"]
        if set(expected) == {"series"} and expected["series"]:
            field = case["field"]
        elif set(expected) != {"error"} or not isinstance(expected["error"], str):
            raise ValueError("expected a nonempty dated series or an engine error code")
        simulation, specification_sha256 = execute((key, ()), case_spec, snapshot)
        baseline_info = {}
        if "baseline_drivers" in case:
            names = case["baseline_drivers"]
            if (not isinstance(names, list) or not names or not all(isinstance(name, str) for name in names)
                    or len(set(names)) != len(names) or "series" not in expected
                    or any(type(value) not in (int, float) for value in expected["series"].values())):
                raise ValueError("effect case requires unique baseline_drivers and a numeric expected series")
            neutral = tuple(sorted(names))
            baseline, baseline_sha256 = execute((key, neutral), _baseline_spec(case_spec, neutral), snapshot)
            actual = _effect_result(simulation, baseline, field)
            baseline_info = {"comparison": "stress_minus_baseline", "baseline_drivers": names,
                             "baseline_specification_sha256": baseline_sha256}
        elif isinstance(simulation, SimulationError):
            actual = {"error": simulation.code}
        elif "series" in expected:
            actual = {"series": {day.day: day.values.get(field) for day in simulation.days}}
        else:
            actual = {"completed": True}
        exact = case.get("exact", False)
        check = {"name": case["name"], "expected": expected, "actual": actual, "exact": exact, **baseline_info,
                 **score_case(actual, expected, field=None if baseline_info else case.get("field"), exact=exact,
                              exact_zero_dates=case.get("exact_zero_dates", ()))}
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
            "scoring_policy_sha256": SCORING_SHA256, "scoring_policy": SCORING_POLICY,
            "module": {"id": module.id, "version": module.version, "sha256": hashlib.sha256(raw).hexdigest()},
            "dependencies": refs, "cases": results, "passed": all(row["passed"] for row in results)}


class InvalidModuleContract(ValueError):
    """The candidate does not satisfy its role's parameterized contract."""


def run_review(raw, definition, plan, *, before_suite=lambda: None):
    from review_policy import (
        CATALOG_SHA256,
        PARAMETERIZED_ROLES,
        POLICY_SHA256,
        REVIEW_POLICY,
        parameterized_suite,
    )

    role, target, checks = plan
    if target in PARAMETERIZED_ROLES:
        generated = parameterized_suite(target, definition)
        if generated is None:
            raise InvalidModuleContract("invalid module contract")
    else:
        generated = None
    context = {check.suite: {"scenario_id": check.event_id, "channel_id": check.channel_id}
               for check in checks}
    paths = dict.fromkeys((*context, *REVIEW_POLICY.get(target, ())))
    reports, suites = [], []
    for path in paths:
        before_suite()
        report = run_suite(raw, path, target=target)
        suite, _ = load_suite(path, definition=definition)
        if path in context:
            report.update(context[path])
            suite.update(context[path])
        reports.append(report)
        suites.append(suite)
    if generated is not None:
        before_suite()
        reports.append(run_suite_bytes(raw, generated, target=target))
        suites.append(load_suite_bytes(generated)[0])
    report = {"role": role, "policy_sha256": POLICY_SHA256, "catalog_sha256": CATALOG_SHA256,
              "scoring_policy_sha256": SCORING_SHA256, "scoring_policy": SCORING_POLICY,
              "scenario_ids": sorted({check.event_id for check in checks}), "suites": reports,
              "passed": all(suite["passed"] for suite in reports)}
    return report, suites


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module", type=Path, help="standalone YAML module")
    parser.add_argument("suite", type=Path, nargs="?", help="explicit versioned suite JSON for diagnostics")
    args = parser.parse_args()
    raw = args.module.read_bytes()
    if args.suite is not None:
        report = run_suite(raw, args.suite)
    else:
        from review_policy import review_plan

        module = read_module(raw)
        try:
            plan = review_plan(module.id)
        except ValueError as exc:
            parser.error(str(exc))
        try:
            report, _ = run_review(raw, module.definition.model_dump(mode="json", exclude_unset=True), plan)
        except InvalidModuleContract as exc:
            parser.exit(1, f"{exc}\n")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    raise SystemExit(0 if report["passed"] else 1)
