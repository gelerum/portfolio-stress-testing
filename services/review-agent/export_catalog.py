"""Export the latest basic module contracts for the scenario planner."""
import hashlib
import json
from pathlib import Path

from simulation_engine.documents import read_module

from scenario_runner import LIBRARY, load_suite


BASE = LIBRARY.parent / "base"
SCENARIOS = Path(__file__).parent / "scenarios"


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
    for path in BASE.glob("*.yaml"):
        raw = path.read_bytes()
        module = read_module(raw)
        if module.id not in latest or module.version > latest[module.id][0].version:
            latest[module.id] = (module, raw)
    entries = []
    for name, (module, raw) in sorted(latest.items()):
        directory = SCENARIOS / name.replace("_", "-")
        candidates = []
        for path in directory.glob("v*/suite.json"):
            metadata = json.loads(path.read_bytes())
            if (metadata.get("target", metadata["id"]) == name and
                    metadata.get("target_version", metadata["version"]) == module.version):
                candidates.append((metadata["version"], path))
        if not candidates:
            raise ValueError(f"No review suite for {name}@{module.version}")
        suite, _ = load_suite(max(candidates)[1])
        definition = module.definition.model_dump(mode="json", exclude_unset=True)
        spec = suite["specification"]
        outputs = definition.get("outputs", {})
        contributions = definition.get("contributions", {})
        reads = set(field_reads(definition)) - outputs.keys()
        entries.append({
            "id": name, "version": module.version, "sha256": hashlib.sha256(raw).hexdigest(),
            "suite_id": suite["id"], "suite_version": suite["version"],
            "requirements": suite["contract"],
            "datasets": {key: {**item, **spec["observed"][key]}
                         for key, item in definition.get("inputs", {}).items()},
            "reads": {key: spec["fields"][key] for key in sorted(reads)},
            "outputs": {key: spec["fields"][key] for key in outputs},
            "contributions": {key: {"kind": expr["kind"], "unit": spec["fields"][key]["unit"]}
                              for key, expr in contributions.items()},
        })
    return {"schema_version": 1, "modules": entries}


if __name__ == "__main__":
    (BASE / "catalog.json").write_text(json.dumps(build_catalog(), indent=2, ensure_ascii=False) + "\n",
                                      encoding="utf-8", newline="\n")
