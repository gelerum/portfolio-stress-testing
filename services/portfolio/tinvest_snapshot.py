"""Explicitly publish the RUB securities sleeve of a selected T-Invest account."""

import argparse
import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen
from uuid import uuid4

from portfolio_snapshot import parse_portfolio

BASE = "https://invest-public-api.tbank.ru/rest/tinkoff.public.invest.api.contract.v1."


def broker_request(method, payload, token):
    request = Request(BASE + method, data=json.dumps(payload).encode(), headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json",
    })
    with urlopen(request, timeout=15) as response:
        raw = response.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("broker response too large")
    return json.loads(raw)


def quote(value):
    units, nano = int(value.get("units", 0)), int(value.get("nano", 0))
    if abs(nano) >= 1_000_000_000 or (units < 0 < nano or nano < 0 < units):
        raise ValueError("invalid broker quotation")
    return Decimal(units) + Decimal(nano).scaleb(-9)


def build_snapshot(account, token, *, request=broker_request):
    payload = request("OperationsService/GetPortfolio", {"accountId": account, "currency": "RUB"}, token)
    captured = datetime.now(UTC)
    positions = []
    total = Decimal(0)
    for row in payload["positions"]:
        kind = row["instrumentType"]
        if kind == "currency":  # Cash is outside this securities-only snapshot.
            continue
        method = {"share": "ShareBy", "etf": "EtfBy"}.get(kind)
        if method is None:
            raise ValueError("broker account contains unsupported non-cash positions")
        uid = row["instrumentUid"]
        instrument = request("InstrumentsService/" + method, {"idType": "INSTRUMENT_ID_TYPE_UID", "id": uid}, token)["instrument"]
        price = row["currentPrice"]
        if instrument["uid"] != uid or instrument["currency"].lower() != "rub" or price["currency"].lower() != "rub":
            raise ValueError("expected a matching RUB-priced instrument")
        quantity, unit_price = quote(row["quantity"]), quote(price)
        if quantity <= 0 or unit_price <= 0:
            raise ValueError("expected long holdings with positive RUB prices")
        value = quantity * unit_price
        positions.append({"ticker": instrument["ticker"], "instrument_uid": uid, "instrument_type": kind,
                          "quantity_unit": "security", "quantity": str(quantity),
                          "position_value_in_valuation_currency": str(value)})
        total += value
    raw = json.dumps({"portfolio_snapshot_id": str(uuid4()), "as_of": captured.isoformat(),
                      "valuation_currency": "RUB", "positions": sorted(positions, key=lambda p: p["ticker"]),
                      "total_positions_value": str(total)}, separators=(",", ":")).encode()
    parse_portfolio(raw)
    return raw


def publish(path, raw):
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(raw)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    publish(args.output, build_snapshot(os.environ["T_INVEST_PORTFOLIO_ACCOUNT_ID"], os.environ["T_INVEST_TOKEN"]))


if __name__ == "__main__":
    main()
