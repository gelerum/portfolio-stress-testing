"""Official Bank of Russia historical tables, not publication-vintage feeds."""

from datetime import date, datetime
from html.parser import HTMLParser
from math import isfinite
from urllib.parse import urlencode
from urllib.request import urlopen

KEY_RATE_URL = "https://www.cbr.ru/hd_base/KeyRate/"
OFZ_CURVE_URL = "https://www.cbr.ru/hd_base/zcyc_params/"
RUONIA_URL = "https://www.cbr.ru/hd_base/ruonia/dynamics/"
RUONIA_HEADERS = [
    "Дата ставки", "Ставка RUONIA, % годовых", "Объем сделок RUONIA, млрд руб.",
    "Количество сделок, ед.", "Количество участников RUONIA, совершавших сделки в данный день, ед.",
    "Минимальная процентная ставка, % годовых", "25-й процентиль по процентным ставкам, % годовых",
    "75-й процентиль по процентным ставкам, % годовых", "Максимальная процентная ставка, % годовых",
    "Статус расчета", "Дата публикации",
]
CURVE_TENORS = dict(zip(
    ("3m", "6m", "9m", "1y", "2y", "3y", "5y", "7y", "10y", "15y", "20y", "30y"),
    ("0,25", "0,5", "0,75", "1", "2", "3", "5", "7", "10", "15", "20", "30"),
    strict=True,
))


class _Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.table = self.row = self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table" and "data" in (dict(attrs).get("class") or "").split():
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in {"th", "td"} and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in {"th", "td"} and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.row:
                self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.tables.append(self.table)
            self.table = None


def parse_table(html, columns):
    parser = _Tables()
    parser.feed(html)
    headers = [["Дата", "Ставка"]] if columns == ("key_rate",) else [
        ["Дата", "Срок до погашения, лет"], [CURVE_TENORS[tenor] for tenor in columns],
    ]
    matches = [table for table in parser.tables if table[:len(headers)] == headers]
    if len(matches) != 1:
        raise ValueError("Банк России вернул таблицу ставок с неожиданными заголовками.")
    points = {}
    for row in matches[0][len(headers):]:
        if len(row) != 1 + len(columns):
            raise ValueError("Неверное число столбцов в таблице ставок Банка России.")
        day = datetime.strptime(row[0], "%d.%m.%Y").date()
        rates = tuple(float(value.replace(",", ".")) for value in row[1:])
        if day in points or not all(isfinite(rate) for rate in rates):
            raise ValueError(f"Повторная дата или неверная ставка Банка России: {day}.")
        points[day] = rates
    return points


def parse_ruonia(html):
    parser = _Tables()
    parser.feed(html)
    matches = [table for table in parser.tables if table and table[0] == RUONIA_HEADERS]
    if len(matches) != 1:
        raise ValueError("Неожиданные заголовки таблицы RUONIA.")
    points = {}
    for row in matches[0][1:]:
        if len(row) != len(RUONIA_HEADERS):
            raise ValueError("Неверное число столбцов в таблице RUONIA.")
        day = datetime.strptime(row[0], "%d.%m.%Y").date()
        published = datetime.strptime(row[-1], "%d.%m.%Y").date()
        value = float(row[1].replace(",", "."))
        if day in points or not isfinite(value) or published < day:
            raise ValueError(f"Неверная или повторная запись RUONIA: {day}.")
        points[day] = value, published
    return points


def _blocks(url, start, end, parser):
    """Request calendar-year blocks; preserve source dates without forward fill."""
    points = {}
    for year in range(start.year, end.year + 1):
        first, last = max(start, date(year, 1, 1)), min(end, date(year, 12, 31))
        query = urlencode({"FromDate": first.strftime("%d.%m.%Y"), "ToDate": last.strftime("%d.%m.%Y")})
        with urlopen(f"{url}?{query}", timeout=30) as response:
            limit = 4 * 1024 * 1024
            body = response.read(limit + 1)
        if len(body) > limit:
            raise ValueError("Таблица ставок Банка России превышает лимит размера.")
        table = parser(body.decode("utf-8-sig"))
        if any(not first <= day <= last for day in table):
            raise ValueError("Банк России вернул даты вне запрошенного интервала.")
        points.update(table)
    return points


def load_ruonia(start, end):
    points = _blocks(RUONIA_URL, start, end, parse_ruonia)
    return [(day, value, published) for day, (value, published) in sorted(points.items()) if published <= end]


def load_table(url, columns, start, end):
    points = _blocks(url, start, end, lambda html: parse_table(html, columns))
    return {column: [(day, points[day][index]) for day in sorted(points)]
            for index, column in enumerate(columns)}
