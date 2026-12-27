"""Export one inventory of the latest local module contracts for the planner."""
import hashlib
import json

from review_policy import PARAMETERIZED_ROLES, REVIEW_POLICY, SCENARIOS, SUITES, review_plan
from scenario_runner import LIBRARY, load_suite
from simulation_engine.documents import read_module

MODULES = LIBRARY.parent
CATALOG = MODULES / "catalog.json"


def field_reads(node):
    if isinstance(node, dict):
        if node.get("op") in ("current", "lag"):
            yield node["name"]
        for value in node.values():
            yield from field_reads(value)
    elif isinstance(node, list):
        for value in node:
            yield from field_reads(value)


def build_catalog():
    latest = {}
    seen = set()
    for path in sorted(LIBRARY.glob("*.v*.yaml")):
        raw = path.read_bytes()
        module = read_module(raw)
        key = (module.id, module.version)
        if key in seen:
            raise ValueError(f"duplicate local module version: {key}")
        seen.add(key)
        if module.id not in latest or module.version > latest[module.id][0].version:
            latest[module.id] = (module, raw, path)
    suite_refs = {path: {"id": key[0], "version": key[1]} for key, path in SUITES.items()}
    entries = []
    for name, (module, raw, path) in sorted(latest.items()):
        _, target, checks = review_plan(name)
        parameterized = target in PARAMETERIZED_ROLES
        required = (tuple(check.suite for check in checks) if parameterized else REVIEW_POLICY[target])
        definition = module.definition.model_dump(mode="json", exclude_unset=True)
        # Fixture metadata describes the contract; the event review plan is selected separately.
        matching = []
        for candidate in (SCENARIOS / name.replace("_", "-")).glob("v*/suite.json"):
            meta = json.loads(candidate.read_bytes())
            if (meta.get("target", meta["id"]) == name
                    and meta.get("target_version", meta["version"]) == module.version):
                matching.append((meta["version"], candidate))
        suite, _ = load_suite(max(matching)[1] if matching else required[0], definition=definition)
        spec = suite["specification"]
        outputs = definition.get("outputs", {})
        contributions = definition.get("contributions", {})
        reads = set(field_reads(definition)) - outputs.keys()
        entries.append({
            "id": name, "version": module.version, "sha256": hashlib.sha256(raw).hexdigest(),
            "file": path.relative_to(MODULES).as_posix(),
            "required_suites": [suite_refs[item] for item in required],
            **({"parameterized_component_review": True} if parameterized else {}),
            "suite_id": suite["id"], "suite_version": suite["version"],
            "requirements": suite["contract"],
            "datasets": {key: {**item, **spec["observed"][key]}
                         for key, item in definition.get("inputs", {}).items()},
            "reads": {key: spec["fields"][key] for key in sorted(reads)},
            "outputs": {key: spec["fields"][key] for key in outputs},
            "contributions": {key: {"kind": expr["kind"], "unit": spec["fields"][key]["unit"]}
                              for key, expr in contributions.items()},
        })
    return {"schema_version": 2, "modules": entries}


if __name__ == "__main__":
    CATALOG.write_text(json.dumps(build_catalog(), indent=2, ensure_ascii=False) + "\n",
                       encoding="utf-8", newline="\n")
