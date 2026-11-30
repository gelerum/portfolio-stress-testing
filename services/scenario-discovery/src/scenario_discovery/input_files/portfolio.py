"""Validate the normalized Portfolio Service snapshot; calculate position weights."""

from decimal import Decimal

from .validation import decimal_value, required_text, timestamp


def process_portfolio(data) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Снимок портфеля должен быть JSON-объектом")
    snapshot_id = required_text(data, "portfolio_snapshot_id")
    as_of = timestamp(required_text(data, "as_of"))
    currency = required_text(data, "valuation_currency")
    total = decimal_value(data.get("total_positions_value"), "total_positions_value")
    rows = data.get("positions")
    if not isinstance(rows, list) or not rows:
        raise ValueError("positions: требуется непустой список")
    positions, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Каждая позиция должна быть объектом")
        uid = required_text(row, "instrument_uid")
        if uid in seen:
            raise ValueError(f"Повторный instrument_uid: {uid}")
        seen.add(uid)
        kind = required_text(row, "instrument_type")
        if kind not in {"share", "bond", "etf", "currency", "other"}:
            raise ValueError(f"Неизвестный instrument_type: {kind}")
        if row.get("quantity_unit") != "security":
            raise ValueError("quantity_unit должен быть security (не лоты)")
        quantity = decimal_value(row.get("quantity"), "quantity")
        value = decimal_value(row.get("position_value_in_valuation_currency"), "position_value_in_valuation_currency")
        positions.append({
            "instrument_uid": uid,
            "ticker": required_text(row, "ticker"),
            "name": required_text(row, "name"),
            "instrument_type": kind,
            "quantity": str(quantity),
            "value": str(value),
            "weight": str(value / total) if total else "0",
        })
    actual = sum((Decimal(p["value"]) for p in positions), Decimal(0))
    if actual != total:
        raise ValueError(f"Сумма позиций {actual} не равна total_positions_value {total}")
    return {
        "schema_version": "0.1",
        "portfolio_snapshot_id": snapshot_id,
        "as_of": as_of.isoformat(),
        "valuation_currency": currency,
        "total_positions_value": str(total),
        "positions": positions,
        "warnings": ["Нулевая стоимость портфеля: веса позиций не определены"] if not total else [],
    }
