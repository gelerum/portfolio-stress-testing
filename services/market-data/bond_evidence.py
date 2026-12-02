"""Offline reader for an immutable, operator-pinned RUB bond evidence capture.

This is not a market RPC series: future contractual dates are not observations
or proof that a payment happened. Captures are not backdated to trade_date.
"""

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from hmac import compare_digest
from pathlib import Path


class BondEvidenceUnavailable(ValueError):
    """The capture cannot be used at the requested cutoff."""


def load_bond_evidence(path: Path, *, isin: str, as_of: datetime, sha256: str):
    if as_of.utcoffset() is None:
        raise ValueError("timezone-aware cutoff required")
    with path.open("rb") as file:
        raw = file.read(256 * 1024 + 1)
    if len(raw) > 256 * 1024 or not compare_digest(hashlib.sha256(raw).hexdigest(), sha256):
        raise BondEvidenceUnavailable("bond evidence size or digest mismatch")
    data = json.loads(raw)
    if (data["schema_version"] != 1 or data["isin"] != isin or data["currency"] != "RUB"
            or data["schedule_status"] != "contractual_not_payment_confirmation"):
        raise BondEvidenceUnavailable("unexpected bond evidence identity or schedule convention")
    known = datetime.fromisoformat(data["captured_at"])
    day = date.fromisoformat(data["mark"]["trade_date"])
    if known.utcoffset() is None or known > as_of or day > known.date():
        raise BondEvidenceUnavailable("bond evidence unavailable at cutoff")
    return data


def dirty_mark_rub(evidence):
    mark = evidence["mark"]
    close, accrued, principal = (Decimal(mark[name]) for name in (
        "close_percent_of_par", "accrued_rub", "outstanding_rub"))
    if (not all(x.is_finite() for x in (close, accrued, principal)) or close <= 0 or principal <= 0
            or accrued < 0 or type(mark["num_trades"]) is not int or mark["num_trades"] <= 0):
        raise BondEvidenceUnavailable("bond mark is not backed by a valid traded close")
    return principal * close / 100 + accrued
