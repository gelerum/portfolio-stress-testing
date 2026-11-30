"""Shared input validation for portfolio and news data."""

from datetime import datetime
from decimal import Decimal, InvalidOperation


def decimal_value(value, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError(f"{field}: ожидается десятичное число")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{field}: некорректное число") from None
    if not result.is_finite() or result < 0:
        raise ValueError(f"{field}: требуется конечное неотрицательное число")
    return result


def required_text(obj, key):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key}: требуется непустая строка")
    return value.strip()


def timestamp(value: str) -> datetime:
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        raise ValueError("Дата должна соответствовать ISO 8601") from None
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("Дата должна содержать часовой пояс")
    return result
