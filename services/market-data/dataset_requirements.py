"""Read-only resolution of typed dataset requirements against vetted source metadata."""

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from eia_chokepoint_context import LIMIT, extract
from history import HISTORY_START, open_history, read_series
from snapshots import NoDataAsOf


@dataclass(frozen=True)
class SeriesShape:
    metric: str
    geography: str
    population: str
    unit: str
    frequency: str
    denominator: str = "none"


@dataclass(frozen=True)
class Requirement:
    input_name: str
    shape: SeriesShape
    first_period: date
    last_period: date
    cutoff: date

    def __post_init__(self):
        if not (HISTORY_START <= self.first_period <= self.last_period <= self.cutoff):
            raise ValueError("required periods must precede or equal the evidence cutoff")
        if self.shape.frequency != "monthly" or self.first_period.day != 1 or self.last_period.day != 1:
            raise ValueError("this intake requires month-start monthly observations")


@dataclass(frozen=True)
class Candidate:
    series_id: str
    shape: SeriesShape
    methodology_url: str


HORMUZ = "strait_of_hormuz"
TANKERS = "tankers_carrying_oil_and_oil_products"
AFFECTED = "affected_insurance_cohort"
SHIPPED = Candidate("eia.hormuz_oil_flow", SeriesShape("tanker_flow", HORMUZ, TANKERS, "mb/d", "quarterly"),
                    "https://www.eia.gov/todayinenergy/detail.php?id=65504")
# Curated classifications are separate from archive content. A source URL or a
# similar label in a file cannot expand the allowlist or redefine a denominator.
CANDIDATES = (SHIPPED,)


def hormuz_inputs(period, cutoff):
    return tuple(Requirement(name, SeriesShape(metric, HORMUZ, TANKERS, unit, "monthly", denominator),
                             period, period, cutoff) for name, metric, unit, denominator in (
        ("baseline_tanker_oil_flow", "tanker_flow", "mb/d", "none"),
        ("affected_insurance_volume_share", "insured_affected_share", "1", "baseline_tanker_volume"),
        ("unreplaced_cancelled_volume_share", "cancelled_after_replacement_share", "1", AFFECTED),
    ))


def route_inputs(scenario, first, last, cutoff):
    if scenario == 6:
        if first != last:
            raise ValueError("the insurance pilot requires one calendar month")
        return hormuz_inputs(first, cutoff)
    if scenario == 10:
        route = "bosporus_strait"
        inputs = (
            ("baseline_tanker_oil_flow", "tanker_flow", TANKERS, "mb/d", "none"),
            ("lost_eligible_tanker_volume_share", "regulation_attributable_loss_share", TANKERS,
             "1", "baseline_tanker_volume"),
        )
    elif scenario == 14:
        route = "panama_canal"
        inputs = (
            ("baseline_canal_transits", "completed_transits", "commercial_vessels", "transits/month", "none"),
            ("eligible_diverted_voyages", "diverted_voyages_eligible_to_return", "diverted_commercial_voyages",
             "voyages/month", "none"),
            ("contract_blocked_return_share", "contract_blocked_return_share", "diverted_commercial_voyages",
             "1", "diverted_voyages_eligible_to_return"),
        )
    else:
        raise ValueError("unsupported route scenario")
    return tuple(Requirement(name, SeriesShape(metric, route, population, unit, "monthly", denominator),
                             first, last, cutoff) for name, metric, population, unit, denominator in inputs)


def audit_route(archive, scenario, first, last, cutoff, *, contextual_eia=None):
    result = {"scenario": scenario, "checks": [resolve(archive, request)
                                               for request in route_inputs(scenario, first, last, cutoff)],
              "context": [], "ready_to_execute": False}
    if contextual_eia is not None:
        raw, digest = contextual_eia
        source = extract(raw, digest)
        result["context"] = [{**item, "source_url": source["source_url"], "raw_sha256": source["raw_sha256"],
                              "historical_availability_verified": False}
                             for item in source["observations"] if item["scenario"] == scenario]
    return result


def _months(first, last):
    while True:
        yield first.isoformat()
        if first == last:
            break
        first = date(first.year + (first.month == 12), first.month % 12 + 1, 1)


def resolve(archive, requirement, *, candidates=CANDIDATES):
    target = asdict(requirement.shape)
    results = []
    for candidate in candidates:
        shape = asdict(candidate.shape)
        if shape["geography"] != target["geography"]:
            continue
        row = {"dataset": candidate.series_id, "methodology_url": candidate.methodology_url, "shape": shape}
        mismatch = [key for key, value in target.items() if value != shape[key]]
        if mismatch:
            row.update(status="incompatible", mismatched_fields=mismatch)
            # Report the archived times even for context, but never export its value as a driver.
            start = HISTORY_START
        else:
            start = requirement.first_period
        try:
            version = read_series(archive, candidate.series_id, start, requirement.cutoff, requirement.cutoff)
        except NoDataAsOf as exc:
            row["first_possible_publication"] = exc.published_at.isoformat() if exc.published_at else None
            if not mismatch:
                row["status"] = "no_data_as_of"
        else:
            observed = {item["date"] for item in version["observations"]}
            row.update(published_at=version["published_at"], latest_period=max(observed),
                       source_url=version["source_url"])
            if not mismatch:
                missing = sorted(set(_months(requirement.first_period, requirement.last_period)) - observed)
                if version["unit"] != shape["unit"] or version["frequency"] != shape["frequency"]:
                    row["status"] = "archive_metadata_mismatch"
                elif missing:
                    row.update(status="missing_periods", missing_periods=missing)
                else:
                    row["status"] = "candidate_for_independent_verification"
        results.append(row)
    found = any(row["status"] == "candidate_for_independent_verification" for row in results)
    return {"input": requirement.input_name, "shape": target, "first_period": requirement.first_period.isoformat(),
            "last_period": requirement.last_period.isoformat(), "cutoff": requirement.cutoff.isoformat(),
            "candidates": results, "status": "verification_required" if found else "no_compatible_candidate",
            "ready_to_execute": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--period", type=date.fromisoformat, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--scenario", type=int, choices=(6, 10, 14), default=6)
    parser.add_argument("--last-period", type=date.fromisoformat, help="Last month of the historical search window")
    parser.add_argument("--context-html", type=Path, help="Optional EIA snapshot, context only")
    parser.add_argument("--context-sha256")
    args = parser.parse_args(argv)
    if bool(args.context_html) != bool(args.context_sha256):
        parser.error("--context-html and --context-sha256 must be provided together")
    contextual_eia = None
    if args.context_html:
        with args.context_html.open("rb") as file:
            contextual_eia = file.read(LIMIT + 1), args.context_sha256
    archive = open_history(args.as_of, path=args.archive)
    result = audit_route(archive, args.scenario, args.period, args.last_period or args.period, args.as_of,
                         contextual_eia=contextual_eia)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
