"""Assemble a completed comparison for storage and the Gateway."""

import hashlib
import math
import re
from datetime import date, timedelta
from uuid import UUID

import grpc

pb = grpc.protos("result_delivery/v1/report.proto")

# Two full SimulationService results (up to 16 MiB each), plus comparison and metadata.
MAX_REPORT_BYTES = 64 * 1024 * 1024
ISSUER_METRIC = "annual_gross_interest_change_rub"


def _branch_values(branch: pb.Branch, metric="portfolio_rub") -> dict[str, float]:
    result = branch.result
    UUID(result.run_id)
    if not all(re.fullmatch(r"[0-9a-f]{64}", digest)
               for digest in (result.specification_sha256, result.snapshot_sha256)):
        raise ValueError("branch requires specification and snapshot SHA-256")
    if not branch.modules or len({ref.id for ref in branch.modules}) != len(branch.modules):
        raise ValueError("branch requires distinct module references")
    for ref in branch.modules:
        if not ref.id or not ref.version or len(ref.sha256) != 32:
            raise ValueError("incomplete module reference")

    values = {}
    for day in result.days:
        if date.fromisoformat(day.day).isoformat() != day.day or day.day in values:
            raise ValueError(f"invalid or duplicate trajectory date: {day.day}")
        value = day.values.get(metric)
        if value is None or value.WhichOneof("value") != "number" or not math.isfinite(value.number):
            raise ValueError(f"missing or invalid {metric} on {day.day}")
        values[day.day] = value.number
    if not values:
        raise ValueError("empty comparison trajectory")
    return values


def compare_branches(context: pb.ReportContext, base: pb.Branch, stress: pb.Branch,
                     tickers: tuple[str, ...], *, unmodeled_positions: int = 0) -> pb.RunReport:
    """Calculate signed portfolio effects and worst-day position contributions."""
    if not tickers or len(set(tickers)) != len(tickers):
        raise ValueError("a nonempty portfolio with unique tickers is required")
    if {ref.id: (ref.version, ref.sha256) for ref in base.modules} != {
        ref.id: (ref.version, ref.sha256) for ref in stress.modules
    }:
        raise ValueError("base and stress must use the same module versions")
    if context.HasField("issuer_interest"):
        raise ValueError("issuer sensitivity cannot be assembled as a portfolio comparison")
    base_values, stress_values = _branch_values(base), _branch_values(stress)
    if base_values.keys() != stress_values.keys():
        raise ValueError("base and stress must use the same dates")
    dates = sorted(base_values)
    deltas = {day: stress_values[day] - base_values[day] for day in dates}
    worst = min(dates, key=deltas.__getitem__)
    chosen = worst if deltas[worst] < 0 else dates[-1]
    risk = pb.RiskInput(base_specification_sha256=base.result.specification_sha256,
                        stress_specification_sha256=stress.result.specification_sha256,
                        snapshot_sha256=base.result.snapshot_sha256, contribution_date=chosen)
    if deltas[worst] < 0:
        risk.worst_date = worst
    for day in dates:
        effect = risk.effects.add(date=day, delta_rub=deltas[day])
        if base_values[day] > 0:
            effect.delta_pct = (deltas[day] / base_values[day]) * 100
    left, right = (next(row.values for row in branch.result.days if row.day == chosen)
                   for branch in (base, stress))
    for ticker in tickers:
        field = f"position_value_{ticker}"
        l, r = left.get(field), right.get(field)
        if any(value is None or value.WhichOneof("value") != "number" or not math.isfinite(value.number)
               for value in (l, r)):
            raise ValueError(f"missing or invalid {field} on {chosen}")
        risk.positions.add(ticker=ticker, delta_rub=r.number - l.number)
    if not math.isclose(math.fsum(item.delta_rub for item in risk.positions), deltas[chosen],
                        rel_tol=1e-12, abs_tol=1e-7):
        raise ValueError("position contributions do not match portfolio delta")
    risk.coverage.modeled_positions = len(tickers)
    risk.coverage.total_positions = len(tickers) + unmodeled_positions
    risk.coverage.comparison_dates = len(dates)
    # Compare like with like: the end-date base valuation, not account marks from another date.
    if not unmodeled_positions and base_values[dates[-1]] > 0:
        end = next(row.values for row in base.result.days if row.day == dates[-1])
        marks = [end.get(f'position_value_{ticker}') for ticker in tickers]
        if all(mark is not None and mark.WhichOneof('value') == 'number'
               and math.isfinite(mark.number) and mark.number > 0 for mark in marks):
            try:
                total = math.fsum(mark.number for mark in marks)
            except OverflowError:
                total = math.inf
            if math.isclose(total, base_values[dates[-1]], rel_tol=1e-12, abs_tol=0):
                risk.coverage.end_base_value_share = 1
    return assemble_report(context, base, stress, risk)


def validate_issuer_drivers(scope, base, stress):
    """Check each executed input, not just the product reported by Engine."""
    if scope.reference_balance_rub != 1_000_000 or not 0 < abs(scope.quoted_rate_delta_pp) <= 10:
        raise ValueError("invalid issuer sensitivity scope")
    for doc, rate in ((base, 0), (stress, scope.quoted_rate_delta_pp / 100)):
        drivers = doc.get("drivers", {})
        expected = {"reference_balance_rub": scope.reference_balance_rub, "lending_rate_change_ratio": rate}
        if set(drivers) != set(expected):
            raise ValueError("issuer sensitivity requires exactly the stated balance and rate drivers")
        for name, value in expected.items():
            driver = drivers[name]
            if (not isinstance(driver, dict) or driver.keys() != {"default"}
                    or type(driver["default"]) not in (int, float)
                    or not math.isclose(driver["default"], value, rel_tol=1e-14, abs_tol=0)):
                raise ValueError(f"issuer sensitivity driver does not match reported scope: {name}")


TANKER_MODULE = ("insured_tanker_transit", 1, bytes.fromhex(
    "828d8830dc30bbfcb828ce31cb55ddefb758295ff4b869cb56741bb448b230ff"))
TANKER_METRIC = "retained_tanker_oil_flow"


def tanker_calendar(scope):
    start = date.fromisoformat(scope.start_date)
    if start.isoformat() != scope.start_date or start.day != 1 or not 2022 <= start.year <= 9998:
        raise ValueError("tanker scope requires a full calendar month")
    end = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    return [(start + timedelta(days=i)).isoformat() for i in range((end - start).days)]


def validate_tanker_inputs(scope, refs, snapshot, base, stress):
    import json

    if ([(r.id, r.version, r.sha256) for r in refs] != [TANKER_MODULE]
            or not 0 <= scope.baseline_mbd <= 10_000 or not 0 <= scope.affected_share <= 1
            or not 0 <= scope.cancelled_share_of_affected <= 1):
        raise ValueError("invalid tanker inputs or exact module ref")
    dates = tanker_calendar(scope)
    cutoff = (date.fromisoformat(dates[0]) - timedelta(days=1)).isoformat()
    if json.loads(snapshot) != {"schema_version": "1", "version": "hypothetical-assumptions",
                                "cutoff": f"{cutoff}T00:00:00Z", "series": {}}:
        raise ValueError("tanker assumptions require an empty pinned scenario snapshot")
    for doc, cancelled in ((base, 0), (stress, scope.cancelled_share_of_affected)):
        expected = {"baseline_tanker_oil_flow": scope.baseline_mbd,
                    "affected_insurance_volume_share": scope.affected_share,
                    "unreplaced_cancelled_volume_share": cancelled}
        if (doc.get("timeline") != {"start": dates[0], "end": dates[-1]}
                or doc.get("drivers") != {name: {"default": value} for name, value in expected.items()}
                or doc.get("observed")):
            raise ValueError("tanker plan does not match stated calendar or assumptions")


def compare_tanker_flow(context, base, stress, unmodeled_positions):
    if (not 0 <= unmodeled_positions <= 128 or not context.scenario_id.startswith("custom-")
            or context.selected_recommendation_json or context.HasField("issuer_interest")
            or base.modules != stress.modules or base.result.snapshot_sha256 != stress.result.snapshot_sha256):
        raise ValueError("invalid physical comparison provenance")
    scope = context.tanker_flow
    dates = tanker_calendar(scope)
    left, right = (_branch_values(branch, TANKER_METRIC) for branch in (base, stress))
    if list(left) != dates or list(right) != dates:
        raise ValueError("missing dates in physical comparison")
    retained = scope.baseline_mbd * (1 - scope.affected_share * scope.cancelled_share_of_affected)
    if any(left[day] != scope.baseline_mbd or not 0 <= right[day] <= left[day]
           or not math.isclose(right[day], retained, rel_tol=1e-12, abs_tol=0) for day in dates):
        raise ValueError("tanker trajectory differs from declared inputs")
    assembled = pb.RunReport(context=context, base=base, stress=stress)
    report = assembled.report
    report.scenario_id, report.run_id = context.scenario_id, str(UUID(context.run_id))
    report.title, report.source = context.title, context.source
    report.limitations.extend(context.assumptions)
    report.coverage.total_positions = unmodeled_positions
    report.coverage.comparison_dates = len(dates)
    output = report.tanker_flow
    output.scope.CopyFrom(scope)
    for day in dates:
        output.days.add(date=day, baseline_mbd=left[day], retained_mbd=right[day])
    output.lost_million_bbl = math.fsum(left[day] - right[day] for day in dates)
    return assembled


def compare_issuer_interest(context: pb.ReportContext, base: pb.Branch, stress: pb.Branch,
                            unmodeled_positions: int) -> pb.RunReport:
    scope = context.issuer_interest
    if (not re.fullmatch(r"[A-Z][A-Z0-9_]{0,23}", scope.ticker)
            or not 1 <= unmodeled_positions <= 128 or scope.reference_balance_rub != 1_000_000
            or not 0 < abs(scope.quoted_rate_delta_pp) <= 10 or base.modules != stress.modules
            or [ref.id for ref in base.modules] != ["lending_rate_sensitivity"]):
        raise ValueError("invalid issuer sensitivity scope or module")
    left, right = (_branch_values(branch, ISSUER_METRIC) for branch in (base, stress))
    if left.keys() != right.keys() or len(left) != 1:
        raise ValueError("issuer sensitivity requires one common comparison date")
    day, = left
    expected = scope.reference_balance_rub * scope.quoted_rate_delta_pp / 100
    if left[day] != 0 or not math.isclose(right[day], expected, rel_tol=1e-12, abs_tol=1e-9):
        raise ValueError("interest change does not match the fixed exposure and stated rate")
    risk = pb.RiskInput(base_specification_sha256=base.result.specification_sha256,
                        stress_specification_sha256=stress.result.specification_sha256,
                        snapshot_sha256=base.result.snapshot_sha256, contribution_date=day)
    risk.effects.add(date=day, delta_rub=right[day])
    if right[day] < 0:
        risk.worst_date = day
    risk.coverage.total_positions = unmodeled_positions
    risk.coverage.comparison_dates = 1
    return assemble_report(context, base, stress, risk)


def assemble_report(context: pb.ReportContext, base: pb.Branch, stress: pb.Branch,
                    risk: pb.RiskInput) -> pb.RunReport:
    """Join both branches and the supplied risk metrics on their common daily timeline."""
    run_id = str(UUID(context.run_id))
    if not all(value.strip() for value in (context.scenario_id, context.title,
                                           context.portfolio_snapshot_id, context.source)):
        raise ValueError("incomplete report context")
    payload = context.selected_recommendation_json
    if (payload or context.scenario_id.startswith("rec-")) and (
            not 0 < len(payload) <= 16 * 1024 or len(context.portfolio_sha256) != 32
            or context.scenario_id != "rec-" + hashlib.sha256(context.portfolio_sha256 + payload).hexdigest()):
        raise ValueError("report does not match the selected recommendation")
    if context.HasField("tanker_flow"):
        raise ValueError("tanker flow cannot be assembled as a ruble comparison")
    issuer = context.HasField("issuer_interest")
    metric = ISSUER_METRIC if issuer else "portfolio_rub"
    base_values = _branch_values(base, metric)
    stress_values = _branch_values(stress, metric)
    if not (base.result.snapshot_sha256 == stress.result.snapshot_sha256 == risk.snapshot_sha256):
        raise ValueError("branches and risk must refer to the same data snapshot")
    if (risk.base_specification_sha256 != base.result.specification_sha256 or
            risk.stress_specification_sha256 != stress.result.specification_sha256):
        raise ValueError("risk refers to different branch specifications")
    effects = {effect.date: effect for effect in risk.effects}
    if len(effects) != len(risk.effects) or not (effects.keys() == base_values.keys() == stress_values.keys()):
        raise ValueError("branch and risk dates must match exactly, with one entry per date")
    if (not risk.HasField("coverage") or risk.coverage.comparison_dates != len(effects) or
            risk.coverage.modeled_positions > risk.coverage.total_positions):
        raise ValueError("inconsistent risk coverage")
    if risk.contribution_date not in effects:
        raise ValueError("contribution date outside comparison")
    tickers = set()
    for item in risk.positions:
        if not item.ticker.strip() or item.ticker in tickers or not math.isfinite(item.delta_rub):
            raise ValueError("invalid or duplicate position contribution")
        tickers.add(item.ticker)

    assembled = pb.RunReport(context=context, base=base, stress=stress)
    report = assembled.report
    report.scenario_id = context.scenario_id
    report.run_id = run_id
    report.title = context.title
    report.source = context.source
    report.limitations.extend(context.assumptions)
    report.limitations.extend(risk.limitations)
    report.coverage.CopyFrom(risk.coverage)
    if issuer:
        if report.coverage.modeled_positions or risk.positions:
            raise ValueError("issuer sensitivity cannot contribute portfolio positions")
        report.issuer_interest.CopyFrom(context.issuer_interest)
    report.contribution_date = risk.contribution_date
    report.positions.extend(risk.positions)
    for day in sorted(effects):
        effect = effects[day]
        baseline, stressed = base_values[day], stress_values[day]
        difference = stressed - baseline
        if not math.isfinite(effect.delta_rub) or not math.isclose(
                effect.delta_rub, difference, rel_tol=1e-12, abs_tol=1e-9):
            raise ValueError(f"risk delta does not match portfolio trajectories on {day}")
        point = report.series.add(date=day, base_rub=baseline, stress_rub=stressed, delta_rub=effect.delta_rub)
        if effect.HasField("delta_pct") != (baseline > 0):
            raise ValueError(f"invalid percentage presence on {day}")
        if effect.HasField("delta_pct"):
            if not math.isfinite(effect.delta_pct) or not math.isclose(
                    effect.delta_pct, (difference / baseline) * 100, rel_tol=1e-12, abs_tol=1e-9):
                raise ValueError(f"risk percentage does not match portfolio trajectories on {day}")
            point.delta_pct = effect.delta_pct
        if risk.HasField("worst_date") and day == risk.worst_date:
            report.worst.CopyFrom(point)

    lowest = min(point.delta_rub for point in report.series)
    if (risk.HasField("worst_date") != (lowest < 0) or
            (risk.HasField("worst_date") and
             (not report.HasField("worst") or report.worst.delta_rub != lowest))):
        raise ValueError("worst date does not match the supplied daily effects")
    return assembled
