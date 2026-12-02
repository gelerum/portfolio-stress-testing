"""Read an operator-provided immutable RUB holdings snapshot for a scenario run."""

import hashlib
import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path


def _decimal(value):
    if not isinstance(value, str):
        raise TypeError("portfolio quantities and valuations must be decimal strings")
    try:
        result = Decimal(value)
    except InvalidOperation as error:
        raise ValueError("invalid portfolio number") from error
    if not result.is_finite() or result < 0:
        raise ValueError("only finite nonnegative quantities and values are supported")
    return result


def read_portfolio(path: Path, *, include_unmodeled=False, include_bond_quantities=False):
    with path.open("rb") as stream:
        raw = stream.read(256 * 1024 + 1)
    return parse_portfolio(raw, include_unmodeled=include_unmodeled, include_bond_quantities=include_bond_quantities)


def parse_portfolio(raw: bytes, *, include_unmodeled=False, include_bond_quantities=False):
    if not 0 < len(raw) <= 256 * 1024:
        raise ValueError("invalid portfolio size")
    doc = json.loads(raw)
    if not isinstance(doc, dict) or doc.get("valuation_currency") != "RUB":
        raise ValueError("expected a RUB portfolio snapshot")
    ident = doc["portfolio_snapshot_id"]
    as_of = datetime.fromisoformat(doc["as_of"])
    if not isinstance(ident, str) or not re.fullmatch(r"[^\s]{1,128}", ident) or as_of.utcoffset() is None:
        raise ValueError("expected an explicit portfolio id and timezone")
    if not isinstance(doc["positions"], list) or not 1 <= len(doc["positions"]) <= 128:
        raise ValueError("expected 1..128 portfolio positions")
    quantities, bonds, uids, total = {}, {}, set(), Decimal(0)
    for row in doc["positions"]:
        ticker, uid = row["ticker"], row["instrument_uid"]
        kind = row["instrument_type"]
        demo_bond = kind == "bond" and doc.get("synthetic_holdings") is True
        if (row["quantity_unit"] != "security" or (kind not in ("share", "etf") and not demo_bond)
                or not re.fullmatch(r"[A-Z0-9_]{1,24}", ticker) or ticker in quantities or ticker in bonds
                or not isinstance(uid, str) or not uid.strip() or uid in uids):
            raise ValueError("expected unique securities: shares, ETFs or educational bonds")
        quantity = _decimal(row["quantity"])
        if demo_bond:
            bonds[ticker] = quantity
        else:
            quantities[ticker] = quantity
        uids.add(uid)
        total += _decimal(row["position_value_in_valuation_currency"])
    if total != _decimal(doc["total_positions_value"]):
        raise ValueError("portfolio positions do not sum to the valuation")
    result = ident, hashlib.sha256(raw).hexdigest(), as_of, quantities
    if include_bond_quantities:
        return (*result, tuple(bonds), bonds)
    return (*result, tuple(bonds)) if include_unmodeled else result
