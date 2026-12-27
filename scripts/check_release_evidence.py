"""Read-only acceptance gate for the 15 original reports and separate Brent control."""

import argparse
import json
import math
from pathlib import Path

if __package__:
    from . import probe_geopolitical_scenarios as probe
else:
    import probe_geopolitical_scenarios as probe

SCOPES = {**dict.fromkeys(probe.COHORTS, "cohort_sensitivity"), 5: "fixed_base_cost", 6: "tanker_sensitivity",
          9: "scoped_quantity", 10: "scoped_quantity", 11: "gas_capacity", 12: "scoped_quantity",
          14: "scoped_quantity", 15: "stated_transfers"}
BRENT_ID = "e1d6e67410e4cfc3df1b4d5fb8c994526cd0939157a7c7108cb3045ea932523c"
BRENT_ARCHIVED_SNAPSHOT = "6573ab03581ddd2b4b2e4a328c8f201002fdb683f122ebeb5063980b30142f3a"
# Independently reproduced with prepare_engine_inputs from the pinned public-test
# archive and Brent manifest; this is not supplied by the release artifact.
BRENT_CURRENT_SNAPSHOT = "5eeaf1c0c9cb5aa4347b3442b9f4e96b1ccdd7155bb44f86fc5aca88255a0be1"
BRENT_REFS = {
    ("oil_price", 5, "bbbf2a3b237f3e53a0a5066be0e4ee5cf83767d5870c66ddb62a4922570e7bca"),
    ("asset_response", 6, "818644004392e7694fdc1c8e68afa5b4b4e9fd30123edddbc9d240a533e73ed9"),
    ("portfolio", 3, "97f841a26ccae9825fbc6ddf125b62a3216c533be1de520a95a56faad5fc6e7c"),
}


def check_geopolitical(artifact):
    originals = probe.parse_scenarios(probe.SCENARIOS.read_text(encoding="utf-8"))
    if artifact["corpusSha256"] != probe.CORPUS_SHA256 or probe.digest(originals) != probe.CORPUS_SHA256:
        raise ValueError("corpus hash mismatch")
    runs = artifact["runs"]
    ids = [row["number"] for row in runs]
    if any(type(n) is not int for n in ids) or sorted(ids) != list(range(1, 16)):
        raise ValueError("expected exactly one row per original scenario 1–15")
    texts = dict(originals)
    used = set()
    for row in runs:
        n = row["number"]
        try:
            if row["state"] not in ("complete", "partial") or row.get("report_error"):
                raise ValueError("report was not saved and reread")
            raw = row["report"]
            run_id = row["runId"]
            if not isinstance(run_id, str) or not run_id or run_id in used:
                raise ValueError("duplicate or missing run ID")
            used.add(run_id)
            saved = probe.check_saved({"runId": run_id, **raw}, run_id, n, texts[n])
            basis = "text_sufficient" if n in (11, 15) else "agent_illustrative"
            if saved["scope"] != SCOPES[n] or saved["inputBasis"] != basis:
                raise ValueError("unexpected report scope or basis")
            if raw.get("evidenceSha256") != saved["evidenceSha256"]:
                raise ValueError("evidence digest mismatch")
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f"scenario #{n}: {exc}") from exc


def _brent_core(report):
    decision = report["decision"]
    execution = decision["execution"]
    positions = {row["ticker"]: (row.get("initialShares", 0), row["shares"]) for row in execution["positions"]}
    if len(positions) != len(execution["positions"]):
        raise ValueError("duplicate executed positions")
    coverage = tuple(report["coverage"][field] for field in ("modeledPositions", "totalPositions", "comparisonDates"))
    series = tuple(decision[world]["series"] for world in ("base", "stress"))
    return report["runId"], report["scenarioId"], coverage, series, positions


def _passport_binding(passport):
    refs = [(row["id"], row["version"], row["sha256"]) for row in passport["modules"]]
    return passport["snapshotSha256"], refs


def check_brent(browser, evidence):
    readback = evidence["report"]
    schema = evidence.get("schemaVersion")
    if schema not in (None, 1):
        raise ValueError("unsupported Brent evidence schema")
    expected_snapshot = BRENT_CURRENT_SNAPSHOT if schema == 1 else BRENT_ARCHIVED_SNAPSHOT
    for report in (browser, readback):
        passport = report.get("passport")
        if passport is not None:
            _check_binding(*_passport_binding(passport), expected_snapshot)
        elif schema == 1:
            raise ValueError("candidate report is missing its passport")
    _check_binding(evidence["snapshot"], [tuple(row) for row in evidence["refs"]], expected_snapshot)
    if schema == 1 and browser["passport"] != readback["passport"]:
        raise ValueError("passport changed on readback")
    identity, scenario, coverage, series, positions = _brent_core(browser)
    if (not identity or scenario != BRENT_ID or coverage != (1, 1, 1)
            or positions != {"LKOH": (10, 8), "SBMM": (0, 591)} or _brent_core(readback) != _brent_core(browser)):
        raise ValueError("report identity, execution, coverage or readback mismatch")
    for world, delta in zip(series, (-8.10, -9.26), strict=True):
        if (len(world) != 1 or world[0]["date"] != "2026-11-30"
                or not all(math.isfinite(world[0][field]) for field in ("holdRub", "rebalanceRub", "deltaRub"))
                or round(world[0]["deltaRub"], 2) != delta):
            raise ValueError("terminal decision differs from the accepted Brent result")
        if abs(world[0]["rebalanceRub"] - world[0]["holdRub"] - world[0]["deltaRub"]) > 0.02:
            raise ValueError("terminal decision does not reconcile")


def _check_binding(snapshot, refs, expected_snapshot):
    if snapshot != expected_snapshot or len(refs) != len(BRENT_REFS) or set(refs) != BRENT_REFS:
        raise ValueError("snapshot or admitted module references changed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--geopolitical", type=Path, required=True)
    parser.add_argument("--brent-browser", type=Path, required=True)
    parser.add_argument("--brent-readback", type=Path, required=True)
    args = parser.parse_args(argv)
    for label, check, paths in (("geopolitical", check_geopolitical, (args.geopolitical,)),
                                ("Brent", check_brent, (args.brent_browser, args.brent_readback))):
        try:
            check(*(json.loads(path.read_text(encoding="utf-8")) for path in paths))
        except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
            parser.exit(1, f"FAIL {label}: {exc}\n")
    print("PASS: 15 original reports (2 text-sufficient, 13 conditional), plus independent Brent control")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
