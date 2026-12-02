"""Assemble a completed comparison for storage and the Gateway."""

import hashlib
import math
import re
from datetime import date
from uuid import UUID

import grpc

pb = grpc.protos("result_delivery/v1/report.proto")

# Two full SimulationService results (up to 16 MiB each), plus comparison and metadata.
MAX_REPORT_BYTES = 64 * 1024 * 1024


def _portfolio_values(branch: pb.Branch) -> dict[str, float]:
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
        value = day.values.get("portfolio_rub")
        if value is None or value.WhichOneof("value") != "number" or not math.isfinite(value.number):
            raise ValueError(f"missing or invalid portfolio_rub on {day.day}")
        values[day.day] = value.number
    if not values:
        raise ValueError("empty portfolio trajectory")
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
    base_values, stress_values = _portfolio_values(base), _portfolio_values(stress)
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
    base_values = _portfolio_values(base)
    stress_values = _portfolio_values(stress)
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
