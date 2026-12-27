"""Operator-pinned educational target weights; never selected from stress prices."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from fractions import Fraction


@dataclass(frozen=True)
class Weight:
    ticker: str
    weight_bp: int
    lot: int


@dataclass(frozen=True)
class TargetProfile:
    id: str
    version: int
    portfolio_id: str
    portfolio_sha256: bytes
    mark_date: str
    fee_bp: int
    cash_weight_bp: int
    excluded_count: int
    weights: tuple[Weight, ...]
    sha256: str


def load_profile(path):
    with open(path, 'rb') as stream:
        raw = stream.read(16_385)
    if len(raw) > 16_384:
        raise ValueError('target profile too large')
    fields = json.loads(raw)
    rows = fields['weights']
    weights = tuple(sorted((Weight(**row) for row in rows), key=lambda row: row.ticker))
    if (set(fields) != {'id', 'version', 'portfolio_id', 'portfolio_sha256', 'mark_date', 'fee_bp',
                        'cash_weight_bp', 'excluded_count', 'weights', 'educational'}
            or fields['educational'] is not True or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', fields['id'])
            or not fields['portfolio_id'] or not re.fullmatch(r'[0-9a-f]{64}', fields['portfolio_sha256'])
            or date.fromisoformat(fields['mark_date']).isoformat() != fields['mark_date']
            or not 2 <= len(weights) <= 32 or len({w.ticker for w in weights}) != len(weights)
            or not all(type(fields[k]) is int and 0 <= fields[k] <= ceiling for k, ceiling in
                       (('fee_bp', 100), ('cash_weight_bp', 10_000), ('excluded_count', 128), ('version', 1000)))
            or not fields['version'] or sum(row.weight_bp for row in weights) + fields['cash_weight_bp'] != 10_000
            or not all(re.fullmatch(r'[A-Z][A-Z0-9]{0,15}', w.ticker) and type(w.weight_bp) is int
                       and 0 <= w.weight_bp <= 10_000 and type(w.lot) is int and 1 <= w.lot <= 100_000 for w in weights)):
        raise ValueError('invalid educational allocation profile')
    return TargetProfile(fields['id'], fields['version'], fields['portfolio_id'], bytes.fromhex(fields['portfolio_sha256']),
                         fields['mark_date'], fields['fee_bp'], fields['cash_weight_bp'], fields['excluded_count'],
                         weights, hashlib.sha256(raw).hexdigest())


def allocate(profile, initial, marks):
    """Sell excess whole lots first, then fund whole-lot buys pro rata.

    Targets use opening value before costs. Fees come out of proceeds; leftover
    cash stays uninvested. Target cash and weights are objectives, not promises.
    """
    initial = {ticker: Fraction(value) for ticker, value in initial.items()}
    marks = {ticker: Fraction(value) for ticker, value in marks.items()}
    positions = dict(initial)
    start = sum(q * marks[t] for t, q in initial.items())
    if start <= 0 or set(initial) != set(marks) or set(initial) != {w.ticker for w in profile.weights}:
        raise ValueError('allocation needs opening marks for the entire profile')
    rate = Fraction(profile.fee_bp, 10_000)
    fees = cash = Fraction(0)
    targets = {w.ticker: start * w.weight_bp / 10_000 / marks[w.ticker] for w in profile.weights}
    for w in profile.weights:
        ticker = w.ticker
        sold = max(0, (positions[ticker] - targets[ticker]) // w.lot) * w.lot
        positions[ticker] -= sold
        value = sold * marks[ticker]
        fees += value * rate
        cash += value * (1 - rate)
    lots = {w.ticker: max(0, (targets[w.ticker] - positions[w.ticker]) // w.lot) for w in profile.weights}
    costs = {w.ticker: w.lot * marks[w.ticker] * (1 + rate) for w in profile.weights}
    demand = sum(lots[ticker] * costs[ticker] for ticker in lots)
    budget = max(0, cash - start * profile.cash_weight_bp / 10_000)
    scale = min(1, budget / demand) if demand else 0
    for w in profile.weights:
        ticker = w.ticker
        bought = int(lots[ticker] * scale)
        positions[ticker] += bought * w.lot
        cash -= bought * costs[ticker]
        fees += bought * w.lot * marks[ticker] * rate
    if cash < 0 or min(positions.values()) < 0 or sum(positions[t] * marks[t] for t in positions) + cash != start - fees:
        raise ValueError('allocation does not self-finance')
    return positions, cash, fees, start
