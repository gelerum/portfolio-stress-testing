"""Load a portfolio snapshot from an Excel workbook or normalized JSON."""

import re
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from .files import read_bytes, read_json
from .validation import decimal_value, required_text, timestamp

METADATA_HEADERS = ("ID снимка", "Дата и время оценки", "Валюта", "Часовой пояс")
POSITION_HEADERS = ("UID инструмента", "Тикер", "Название", "Тип", "Количество", "Стоимость позиции")
POSITION_FIELDS = (
    "instrument_uid", "ticker", "name", "instrument_type", "quantity", "position_value_in_valuation_currency",
)


def load_portfolio(path: Path) -> dict:
    suffix = path.suffix.lower()
    if suffix == ".json":
        return read_json(path)
    if suffix != ".xlsx":
        raise ValueError("Портфель должен быть файлом .xlsx или .json")
    try:
        return load_excel_portfolio(path)
    except (InvalidFileException, BadZipFile, ParseError, KeyError) as error:
        raise ValueError(f"Некорректная книга Excel: {path.name}") from error


def load_excel_portfolio(path: Path) -> dict:
    workbook = load_workbook(BytesIO(read_bytes(path)), read_only=True, keep_links=False)
    try:
        if "Portfolio" not in workbook.sheetnames:
            raise ValueError("В Excel-файле нужен лист Portfolio")
        sheet = workbook["Portfolio"]
        # Parse all physical rows even if the producer saved an incorrect used range.
        sheet.reset_dimensions()
        metadata = sheet.iter_rows(min_row=1, max_row=2, max_col=4, values_only=True)
        if next(metadata, None) != METADATA_HEADERS:
            raise ValueError("Заголовки метаданных в строке 1 должны совпадать с примером")
        snapshot_id, local_time, currency, offset = next(metadata, (None,) * 4)
        if not isinstance(local_time, datetime):
            raise ValueError("Лист Portfolio, B2: введите дату и время как значение Excel")
        if not isinstance(offset, str) or not re.fullmatch(r"UTC[+-](?:[01]\d|2[0-3]):[0-5]\d", offset):
            raise ValueError("Лист Portfolio, D2: укажите часовой пояс в формате UTC+07:00")
        as_of = timestamp(local_time.isoformat() + offset[3:]).isoformat()

        rows = sheet.iter_rows(min_row=4, max_col=6, values_only=True)
        if next(rows, None) != POSITION_HEADERS:
            raise ValueError("Заголовки позиций в строке 4 должны совпадать с примером")

        positions = []
        total = Decimal(0)
        for row_number, values_row in enumerate(rows, start=5):
            if all(value is None or value == "" for value in values_row):
                continue
            row = dict(zip(POSITION_FIELDS, values_row, strict=True))
            try:
                # Cells contain values. A formula has no reliable result outside Excel.
                if any(isinstance(value, str) and value.startswith("=") for value in values_row):
                    raise ValueError("введите значения вместо формул")
                position = {field: required_text(row, field) for field in POSITION_FIELDS[:4]}
                quantity = decimal_value(row["quantity"], "Количество")
                value = decimal_value(row["position_value_in_valuation_currency"], "Стоимость позиции")
            except ValueError as error:
                raise ValueError(f"Лист Portfolio, строка {row_number}: {error}") from error
            total += value
            positions.append({**position, "quantity": str(quantity), "quantity_unit": "security",
                              "position_value_in_valuation_currency": str(value)})
        return {
            "portfolio_snapshot_id": snapshot_id,
            "as_of": as_of,
            "valuation_currency": currency,
            "total_positions_value": str(total),
            "positions": positions,
        }
    finally:
        workbook.close()
