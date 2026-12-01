"""Git-owned role requirements, shared by the review service and offline CLI."""
import hashlib
import json
from pathlib import Path


SCENARIOS = Path(__file__).resolve().with_name("scenarios")


def suite_catalog():
    catalog = {}
    for path in SCENARIOS.glob("*/v*/suite.json"):
        suite = json.loads(path.read_bytes())
        key = (suite["id"], suite["version"])
        if key in catalog:
            raise ValueError(f"duplicate scenario suite: {key}")
        catalog[key] = path
    return catalog


def load_policy(suites, policy_path):
    raw = policy_path.read_bytes()
    policy = json.loads(raw)
    if policy["schema_version"] != 1:
        raise ValueError("unsupported review policy schema")
    result = {}
    for role, refs in policy["modules"].items():
        keys = [(item["id"], item["version"]) for item in refs]
        if not keys or len(set(keys)) != len(keys):
            raise ValueError(f"empty or duplicate suite list for {role}")
        paths = []
        for key in keys:
            if key not in suites:
                raise ValueError(f"unknown required suite {key} for {role}")
            path = suites[key]
            suite = json.loads(path.read_bytes())
            if suite.get("target", suite["id"]) != role:
                raise ValueError(f"suite {key} does not target {role}")
            if not suite["cases"]:
                raise ValueError(f"required suite {key} has no cases")
            paths.append(path)
        result[role] = tuple(paths)
    return result, hashlib.sha256(raw).hexdigest()


SUITES = suite_catalog()
REVIEW_POLICY, POLICY_SHA256 = load_policy(SUITES, SCENARIOS / "review-policy.json")
