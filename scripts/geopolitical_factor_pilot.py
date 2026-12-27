"""Run the 15 hypotheses through an opt-in, offline GPR sensitivity experiment.

The global GPR benchmark is the same at the same cutoff/horizon for every text.
It is not a forecast of the event or an assertion that GPR is its main channel.
No model is admitted and no portfolio amount is emitted by this runner.
"""

import argparse
import hashlib
import json
from datetime import date
from pathlib import Path

from conditional_factors import (
    SERIES_ID,
    FactorRequest,
    FactorUnavailable,
    calculate_gpr,
)
from history import HISTORY_START, read_series
from probe_geopolitical_scenarios import SCENARIOS, parse_scenarios
from snapshots import NoDataAsOf

# A study-design guard, not a significance threshold or model admission criterion.
MIN_RELEASES_FOR_STUDY = 52


def study_readiness(archive, cutoff):
    """Count verified publication dates, not rows in the newest retrospective workbook."""
    observed_by_release = {}
    for version in archive["series"].get(SERIES_ID, ()):
        published = version.get("published_at")
        if (not published or published > cutoff.isoformat()
                or version.get("params", {}).get("publication_evidence", {}).get("kind")
                != "github_public_master_push"):
            continue
        last_observation = max((day for day, value, available, _ in version["observations"]
                                if value is not None and day < published and available == published), default="")
        observed_by_release[published] = max(last_observation, observed_by_release.get(published, ""))
    vintage_dates = sorted(observed_by_release)
    newest, advancing = "", 0
    for day in vintage_dates:
        if observed_by_release[day] > newest:
            newest = observed_by_release[day]
            advancing += 1
    return {
        "verified_release_dates": len(vintage_dates),
        "advancing_observation_release_dates": advancing,
        "first_verified_release": vintage_dates[0] if vintage_dates else None,
        "last_verified_release": vintage_dates[-1] if vintage_dates else None,
        "minimum_advancing_release_dates_for_study": MIN_RELEASES_FOR_STUDY,
        "state": "insufficient_pit_vintages" if advancing < MIN_RELEASES_FOR_STUDY else "not_run",
        "portfolio_model_admitted": False,
    }


def run(archive, rows, cutoff, horizon, *, archive_sha256):
    if (archive.get("schema_version") != 1 or archive.get("start") != HISTORY_START.isoformat()
            or not HISTORY_START <= cutoff <= date.fromisoformat(archive["through"])):
        raise ValueError("unsupported Market Data archive or cutoff outside its coverage")
    if not 1 <= horizon <= 90:
        raise ValueError("horizon must be 1..90 calendar days")
    try:
        vintage = read_series(archive, SERIES_ID, HISTORY_START, cutoff, cutoff)
    except NoDataAsOf:
        vintage = None
    outcomes = []
    for number, text in rows:
        record = {"number": number, "description": text,
                  "description_sha256": hashlib.sha256(text.encode()).hexdigest(),
                  "event_to_factor": "planning_gap", "portfolio_positions_evaluated": 0}
        try:
            if vintage is None:
                raise FactorUnavailable("no evidenced GPR release at the cutoff")
            record["sensitivity"] = calculate_gpr(FactorRequest(
                original_text=text, as_of=cutoff, horizon_calendar_days=horizon,
                exclusions=(), shock_kind="illustrative_historical_range",
            ), vintage)
            record["state"] = "illustrative_factor_only"
        except FactorUnavailable as exc:
            record.update(state="blocked", code="planning_gap", reason=str(exc))
        outcomes.append(record)
    return {"schema_version": 1, "experiment": "common_gpr_benchmark_not_event_estimate",
            "as_of": cutoff.isoformat(), "archive_sha256": archive_sha256,
            "horizon_calendar_days": horizon, "study": study_readiness(archive, cutoff),
            "factor_sensitivities": sum(row["state"] == "illustrative_factor_only" for row in outcomes),
            "event_estimates": 0, "portfolio_estimates": 0, "runs": outcomes}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--horizon-days", type=int, required=True, help="Calendar lag of benchmark, not event duration")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    raw = args.archive.read_bytes()
    result = run(json.loads(raw), parse_scenarios(SCENARIOS.read_text(encoding="utf-8")),
                 args.as_of, args.horizon_days, archive_sha256=hashlib.sha256(raw).hexdigest())
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2, allow_nan=False)
        file.write("\n")
    print(f"Factor benchmarks: {result['factor_sensitivities']}/15; event estimates: 0/15; "
          f"portfolio estimates: 0/15; empirical study: {result['study']['state']}")


if __name__ == "__main__":
    main()
