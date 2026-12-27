"""One fixed, pre-shock, whole-lot transfer valued on admitted Engine paths."""

import hashlib
import json
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from fractions import Fraction
from math import ceil, fsum, isclose, isfinite

import grpc

from .target_allocation import allocate

pb = grpc.protos("scenario_agent/v1/scenario.proto")
MODEL = "pre-shock-common-mark-lots-v1"


def _decimal(value):
    n = D(str(value))
    if not n.is_finite():
        raise ValueError("nonfinite decision input")
    return n


def _execution(spec, initial, marks, fee_bp):
    sell, buy = spec.sell_ticker, spec.buy_ticker
    # Exact rational arithmetic keeps division from rounding below a whole-lot
    # boundary. Round only when serializing to the existing protobuf doubles.
    initial = {ticker: Fraction(value) for ticker, value in initial.items()}
    marks = {ticker: Fraction(value) for ticker, value in marks.items()}
    rate = Fraction(fee_bp, 10_000)
    start = sum(initial[t] * marks[t] for t in initial)
    target = Fraction(spec.target_weight_bp, 10_000)
    net_ratio = (1 - rate) / (1 + rate)
    desired = target * start / (net_ratio + target * (1 - net_ratio))
    n_sell = min(initial[sell], desired / marks[sell]) // spec.sell_lot * spec.sell_lot
    proceeds = n_sell * marks[sell] * (1 - rate)
    n_buy = proceeds // (marks[buy] * (1 + rate) * spec.buy_lot) * spec.buy_lot
    positions = dict(initial)
    fees = cash = Fraction(0)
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


def _world(dates, paths, execution, *, details=True, include_prices=False):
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
            if include_prices:
                point.asset_prices_rub.extend(prices)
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


def historical_var(snapshot, decision, sessions=5):
    """Historical simulation from joint close-to-close windows, at fixed opening weights."""
    positions = decision.execution.positions
    series = json.loads(snapshot)['series']
    last_publication = date.fromisoformat(decision.mark_date) + timedelta(days=1)
    if not positions or sessions != 5 or set(series) != {pos.ticker for pos in positions}:
        raise ValueError('incomplete historical risk coverage')
    closes = {}
    for pos in positions:
        ticker = pos.ticker
        item = series[ticker]
        if item['dataset'] != f'moex.close.{ticker}' or item['unit'] != 'RUB/share':
            raise ValueError('unexpected historical risk series')
        rows = {}
        for row in item['rows']:
            day, value = row['day'], row['value']
            if (day > decision.mark_date or day in rows or not isfinite(value) or value <= 0
                    or datetime.fromisoformat(row['available_at']).date() > last_publication):
                raise ValueError('invalid historical risk observation')
            rows[day] = value
        if not isclose(rows.get(decision.mark_date, 0), pos.mark_rub, rel_tol=1e-10):
            raise ValueError('historical risk anchor differs from execution marks')
        closes[ticker] = rows
    # The pinned demo has five weekday sessions; do not mix weekend candles
    # into the measured horizon, even if the vendor publishes them.
    dates = sorted(day for day in set.intersection(*(set(rows) for rows in closes.values()))
                   if date.fromisoformat(day).weekday() < 5)
    losses = ([], [])
    # Reject overly long intervals caused by missing closes instead of calling them five sessions.
    for first, last in zip(dates, dates[sessions:]):
        if (date.fromisoformat(last) - date.fromisoformat(first)).days > 10:
            continue
        changes = [pos.mark_rub * (closes[pos.ticker][last] / closes[pos.ticker][first] - 1) for pos in positions]
        losses[0].append(-fsum(pos.initial_shares * change for pos, change in zip(positions, changes, strict=True)))
        losses[1].append(-fsum(pos.shares * change for pos, change in zip(positions, changes, strict=True)))
    count = len(losses[0])
    if count < 60:
        raise ValueError('historical VaR requires at least 60 aligned windows')
    rank = ceil(.95 * count) - 1
    return pb.DecisionRisk(horizon_sessions=sessions, confidence_pct=95, samples=count,
        hold_var_rub=max(0, sorted(losses[0])[rank]), rebalance_var_rub=max(0, sorted(losses[1])[rank]),
        first_close=dates[0], last_close=dates[-1], snapshot_sha256=hashlib.sha256(snapshot).hexdigest())


def _target_decision(profile, initial, marks, dates, paths):
    quantities, cash, fees, start = allocate(profile, initial, marks)
    traded = any(q != initial[ticker] for ticker, q in quantities.items())
    positions = [pb.DecisionPosition(ticker=t, shares=float(q), initial_shares=float(initial[t]),
                    mark_rub=float(marks[t]), weight_pct=float(100 * q * Fraction(marks[t]) / (start - fees)))
                 for t, q in sorted(quantities.items())]
    execution = pb.DecisionExecution(status="partial" if traded else "skipped",
        reason="target_lots_and_cash" if traded else "no_whole_lot_changes", fees_rub=float(fees),
        cash_rub=float(cash), start_rub=float(start), positions=positions)
    fingerprint = hashlib.sha256(bytes.fromhex(profile.sha256) + execution.SerializeToString(deterministic=True)).hexdigest()
    return pb.DecisionComparison(execution_model="pre-shock-target-weights-lots-v1", mark_date=profile.mark_date,
        fee_bp=profile.fee_bp, execution=execution, base=_world(dates, paths[0], execution, include_prices=True),
        stress=_world(dates, paths[1], execution, include_prices=True), target_allocation=pb.TargetAllocation(id=profile.id,
            version=profile.version, policy_sha256=profile.sha256, execution_sha256=fingerprint,
            cash_weight_bp=profile.cash_weight_bp, educational=True,
            weights=[pb.TargetWeight(ticker=w.ticker, weight_bp=w.weight_bp, lot=w.lot) for w in profile.weights]),
        limitations=["Учебная сделка выполнена один раз по общим ценам до шока, только на покрытой части портфеля.",
                     "Целевые веса заданы до расчёта. Комиссии и целые лоты могут оставлять отклонения и остаток денег.",
                     "Модель не выставляет брокерские поручения и не учитывает спред, налоги и дивиденды."])


def _number(record, name):
    if name not in record.values or record.values[name].WhichOneof("value") != "number":
        raise ValueError("missing decision valuation output")
    return record.values[name].number


def compare_decisions(spec, scenarios, runs, baseline_dates, tickers, *, profile=None):
    sell, buy = spec.sell_ticker, spec.buy_ticker
    tickers = tuple(sorted(set(tickers) if profile else set(tickers) | {buy}))
    if not profile and (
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
    if common[0] != common[1] or (not profile and (common[0][sell][0] <= 0 or common[0][buy][0])):
        raise ValueError("rebalance requires one starting portfolio and an unheld destination")
    initial = {t: q for t, (q, _) in common[0].items()}
    marks = {t: p for t, (_, p) in common[0].items()}
    as_of = {baseline_dates[f"asset_price_{t}"] for t in tickers}
    if len(as_of) != 1:
        raise ValueError("rebalance needs one shared pre-shock market mark date")
    mark_date = as_of.pop()
    if profile and mark_date != profile.mark_date:
        raise ValueError("different pre-shock mark from the target profile")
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
    if profile:
        return _target_decision(profile, initial, marks, dates, paths)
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
