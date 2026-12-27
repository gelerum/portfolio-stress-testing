"""Trusted event → channel → role bindings for offline review."""
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

MIN_EVENTS = 2


@dataclass(frozen=True)
class ScenarioCheck:
    event_id: str
    channel_id: str
    suite: Path


def load_catalog(path, suites, component_roles):
    raw = path.read_bytes()
    catalog = json.loads(raw)
    if catalog["schema_version"] != 1:
        raise ValueError("unsupported scenario catalog schema")
    roles = catalog["roles"]
    if set(roles.values()) != set(component_roles):
        raise ValueError("catalog roles must cover the existing component contracts")
    # Module IDs may share one review role, but a fixture contract belongs to one role only.
    if len(set(roles.values())) != len(roles):
        raise ValueError("catalog roles must use distinct fixture targets")
    bindings, checks, used, suite_events = {}, {}, set(), {}
    for module_id, role in catalog["modules"].items():
        if role not in roles:
            raise ValueError(f"unknown role {role} for {module_id}")
        bindings[module_id] = (role, roles[role])
    for role, target in roles.items():
        if bindings.get(target) != (role, target):
            raise ValueError(f"missing canonical module {target} for {role}")
    for event_id, event in catalog["scenarios"].items():
        if event["kind"] not in ("offline", "historical") or not event["title"].strip():
            raise ValueError(f"invalid scenario {event_id}")
        for channel_id, channel in event["channels"].items():
            if not channel["description"].strip():
                raise ValueError(f"missing description for {event_id}/{channel_id}")
            for role, refs in channel["roles"].items():
                if role not in roles:
                    raise ValueError(f"unknown role {role} in {event_id}/{channel_id}")
                if refs and event["kind"] != "offline":
                    raise ValueError(f"historical scenario {event_id} is not an executable fixture")
                for ref in refs:
                    key = (ref["id"], ref["version"])
                    if key not in suites or key in used or suite_events.setdefault(key[0], event_id) != event_id:
                        raise ValueError(f"unknown or reused scenario suite: {key}")
                    suite_path = suites[key]
                    suite = json.loads(suite_path.read_bytes())
                    if suite.get("target", suite["id"]) != roles[role] or not suite["cases"]:
                        raise ValueError(f"invalid scenario suite {key} for {role}")
                    used.add(key)
                    checks.setdefault(role, []).append(ScenarioCheck(event_id, channel_id, suite_path))
    return bindings, {role: tuple(entries) for role, entries in checks.items()}, hashlib.sha256(raw).hexdigest()


def select_checks(module_id, bindings, checks):
    if module_id not in bindings:
        raise ValueError(f"no approved review role for module {module_id}")
    role, target = bindings[module_id]
    selected = checks.get(role, ())
    count = len({entry.event_id for entry in selected})
    if count < MIN_EVENTS:
        raise ValueError(f"review role {role} has {count} executable events; requires {MIN_EVENTS}")
    return role, target, selected
