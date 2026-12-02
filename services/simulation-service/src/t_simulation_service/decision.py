"""One fixed, pre-shock, whole-lot transfer valued on admitted Engine paths."""

from datetime import date
from decimal import Decimal as D
from math import fsum, isclose, isfinite

import grpc

pb = grpc.protos("scenario_agent/v1/scenario.proto")
MODEL = "pre-shock-common-mark-lots-v1"


def _decimal(value):
    n = D(str(value))
    if not n.is_finite():
        raise ValueError("nonfinite decision input")
    return n


def _execution(spec, initial, marks, fee_bp):
    sell, buy = spec.sell_ticker, spec.buy_ticker
    rate = D(fee_bp) / 10_000
    start = sum(initial[t] * marks[t] for t in initial)
    target = D(spec.target_weight_bp) / 10_000
    net_ratio = (1 - rate) / (1 + rate)
    desired = target * start / (net_ratio + target * (1 - net_ratio))
    n_sell = min(initial[sell], desired / marks[sell]) // spec.sell_lot * spec.sell_lot
    proceeds = n_sell * marks[sell] * (1 - rate)
    n_buy = proceeds // (marks[buy] * (1 + rate) * spec.buy_lot) * spec.buy_lot
    positions = dict(initial)
    fees = cash = D(0)
    if not target:
        status, reason = "skipped", "zero_target"
    elif not n_sell or not n_buy:
        status, reason = "skipped", "paired_lots_unavailable"
    else:
        positions[sell] -= n_sell
        positions[buy] += n_buy
        cost = n_buy * marks[buy]
        fees = (n_sell * marks[sell] + cost) * rate
        cash = proceeds - cost * (1 + rate)
        status, reason = (
            ("filled", "") if cost == target * (start - fees) else ("partial", "lots_or_sell_limit")
        )
    if (
        cash < 0
        or min(positions.values()) < 0
        or sum(positions[t] * marks[t] for t in positions) + cash != start - fees
    ):
        raise ValueError("decision does not self-finance")
    result = pb.DecisionExecution(
        status=status, reason=reason, fees_rub=float(fees), cash_rub=float(cash), start_rub=float(start)
    )
    for t, qty in sorted(positions.items()):
        result.positions.add(
            ticker=t,
            shares=float(qty),
            initial_shares=float(initial[t]),
            mark_rub=float(marks[t]),
            weight_pct=float(100 * qty * marks[t] / (start - fees)),
        )
    return result


def _world(dates, paths, execution, *, details=True):
    result = pb.DecisionWorld(worst_cash_rub=execution.cash_rub)
    hold_peak, rebalanced_peak = execution.start_rub, execution.start_rub
    worst = None
    for day, prices in zip(dates, paths, strict=True):
        hold = fsum(
            pos.initial_shares * price for pos, price in zip(execution.positions, prices, strict=True)
        )
        contributions = [
            (pos.shares - pos.initial_shares) * price
            for pos, price in zip(execution.positions, prices, strict=True)
        ]
        delta = fsum([execution.cash_rub, *contributions])
        alt = fsum(
            [
                execution.cash_rub,
                *(pos.shares * price for pos, price in zip(execution.positions, prices, strict=True)),
            ]
        )
        if not isclose(alt - hold, delta, rel_tol=1e-8, abs_tol=max(1e-8, 1e-12 * hold)):
            raise ValueError("decision attribution does not reconcile")
        hold_peak, rebalanced_peak = max(hold, hold_peak), max(alt, rebalanced_peak)
        result.hold_drawdown_pct = max(result.hold_drawdown_pct, 100 * (1 - hold / hold_peak))
        result.rebalance_drawdown_pct = max(result.rebalance_drawdown_pct, 100 * (1 - alt / rebalanced_peak))
        point = pb.DecisionPoint(date=day, hold_rub=hold, rebalance_rub=alt, delta_rub=delta)
        if details:
            result.series.append(point)
        if worst is None or delta < worst[0].delta_rub:
            worst = point, contributions
    if not details:
        return point.delta_rub, worst[0].delta_rub
    result.worst.CopyFrom(worst[0])
    for pos, contribution in zip(execution.positions, worst[1], strict=True):
        result.worst_positions.add(ticker=pos.ticker, delta_rub=contribution)
    return result


def _sensitivity(spec, initial, marks, dates, base, stress):
    paths = {0: base, 100: stress}
    for amplitude in (25, 50):
        ratio = amplitude / 100
        paths[amplitude] = [
            tuple((1 - ratio) * x + ratio * y for x, y in zip(a, b, strict=True))
            for a, b in zip(base, stress, strict=True)
        ]
    for fee in sorted({0, 10, 40, 100, spec.fee_bp}):
        execution = _execution(spec, initial, marks, fee)
        base_end, base_worst = _world(dates, base, execution, details=False)
        for amplitude, path in sorted(paths.items()):
            end, worst = (
                _world(dates, path, execution, details=False) if amplitude else (base_end, base_worst)
            )
            yield pb.SensitivityPoint(
                amplitude_pct=amplitude,
                fee_bp=fee,
                base_end_delta_rub=base_end,
                stress_end_delta_rub=end,
                stress_worst_delta_rub=worst,
                execution_status=execution.status,
            )


def _number(record, name):
    if name not in record.values or record.values[name].WhichOneof("value") != "number":
        raise ValueError("missing decision valuation output")
    return record.values[name].number


def compare_decisions(spec, scenarios, runs, baseline_dates, tickers):
    sell, buy = spec.sell_ticker, spec.buy_ticker
    tickers = tuple(sorted(set(tickers) | {buy}))
    if (
        sell == buy
        or sell not in tickers
        or not 1 <= spec.sell_lot <= 100_000
        or not 1 <= spec.buy_lot <= 100_000
        or spec.fee_bp > 100
        or spec.target_weight_bp > 4_000
        or not 2 <= len(tickers) <= 32
    ):
        raise ValueError("unsupported rebalance parameters")
    fields = {f"quantity_{t}" for t in tickers}
    common = []
    for doc in scenarios:
        quantity_fields = {name for name in doc["drivers"] if name.startswith("quantity_")}
        if not fields <= quantity_fields or any(
            doc["drivers"][name].get("periods") or _decimal(doc["drivers"][name]["default"]) != 0
            for name in quantity_fields - fields
        ):
            raise ValueError("rebalance requires complete holdings and reserve price coverage")
        starting = {}
        for t in tickers:
            quantity, asset = f"quantity_{t}", f"asset_price_{t}"
            driver = doc["drivers"][quantity]
            if (
                driver.get("periods")
                or doc["fields"][quantity]["unit"] != "share"
                or doc["fields"][asset]["unit"] != "RUB/share"
                or len(doc["initial"][asset]) != 1
            ):
                raise ValueError("expected fixed share quantities and pre-shock RUB marks")
            qty, mark = _decimal(driver["default"]), _decimal(doc["initial"][asset][0])
            if qty < 0 or mark <= 0:
                raise ValueError("invalid opening mark or holding")
            starting[t] = qty, mark
        common.append(starting)
    if common[0] != common[1] or common[0][sell][0] <= 0 or common[0][buy][0]:
        raise ValueError("rebalance requires one starting portfolio and an unheld destination")
    initial = {t: q for t, (q, _) in common[0].items()}
    marks = {t: p for t, (_, p) in common[0].items()}
    as_of = {baseline_dates[f"asset_price_{t}"] for t in tickers}
    if len(as_of) != 1:
        raise ValueError("rebalance needs one shared pre-shock market mark date")
    mark_date = as_of.pop()
    paths = []
    dates = [record.day for record in runs[0].days]
    if (
        not 1 <= len(dates) <= 366
        or dates != sorted(set(dates))
        or date.fromisoformat(mark_date) >= date.fromisoformat(dates[0])
        or runs[0].snapshot_sha256 != runs[1].snapshot_sha256
    ):
        raise ValueError("rebalance paths must use one snapshot and strictly aligned dates")
    for run in runs:
        if [record.day for record in run.days] != dates:
            raise ValueError("rebalance paths must use one date grid")
        prices = []
        for record in run.days:
            row = tuple(_number(record, f"asset_price_{t}") for t in tickers)
            if not all(isfinite(p) and p > 0 for p in row) or not isclose(
                fsum(float(initial[t]) * p for t, p in zip(tickers, row, strict=True)),
                _number(record, "portfolio_rub"),
                abs_tol=0.005,
                rel_tol=1e-12,
            ):
                raise ValueError("hold valuation does not reconcile with Engine")
            prices.append(row)
        paths.append(prices)
    execution = _execution(spec, initial, marks, spec.fee_bp)
    return pb.DecisionComparison(
        execution_model=MODEL,
        mark_date=mark_date,
        sell_ticker=sell,
        buy_ticker=buy,
        target_weight_bp=spec.target_weight_bp,
        fee_bp=spec.fee_bp,
        sell_lot=spec.sell_lot,
        buy_lot=spec.buy_lot,
        execution=execution,
        base=_world(dates, paths[0], execution),
        stress=_world(dates, paths[1], execution),
        sensitivity=list(_sensitivity(spec, initial, marks, dates, *paths)),
        limitations=[
            "Одна расчётная сделка до шока по общей отметке закрытия.",
            "Нет брокерского исполнения, спреда, налогов или дивидендов.",
        ],
    )
