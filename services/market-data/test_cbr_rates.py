import unittest
from datetime import date
from unittest.mock import patch

from cbr_rates import (
    CURVE_TENORS,
    KEY_RATE_URL,
    OFZ_CURVE_URL,
    RUONIA_HEADERS,
    parse_ruonia,
    parse_table,
)
from loaders import load_cbr_rate_observations


def markup(headers, values):
    return '<table class="data spaced">' + ''.join(
        '<tr>' + ''.join(f'<{tag}>{value}</{tag}>' for value in row) + '</tr>'
        for tag, rows in (("th", headers), ("td", values)) for row in rows
    ) + '</table>'


class CbrRatesTests(unittest.TestCase):
    def test_key_rate_and_curve_with_linked_dates(self):
        key = markup([["Дата", "Ставка"]], [["28.02.2022", "20,00"]])
        self.assertEqual(parse_table(key, ("key_rate",)), {date(2022, 2, 28): (20.0,)})
        header = [["Дата", "Срок до погашения, лет"], list(CURVE_TENORS.values())]
        curve = markup(header, [['<a href="zcyc/">08.02.2024</a>', *[f"{n},50" for n in range(12)]]])
        values = parse_table(curve, tuple(CURVE_TENORS))[date(2024, 2, 8)]
        self.assertEqual(values[tuple(CURVE_TENORS).index("10y")], 8.5)
        header[1].reverse()
        with self.assertRaisesRegex(ValueError, "заголовками"):
            parse_table(markup(header, []), tuple(CURVE_TENORS))

    def test_reject_duplicate_nonfinite_or_malformed_rows(self):
        headers = [["Дата", "Ставка"]]
        for rows in ([['01.02.2024', '16,00']] * 2, [['01.02.2024', 'nan']], [['01.02.2024']]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                parse_table(markup(headers, rows), ("key_rate",))

    def test_grouped_fetch_and_no_fill(self):
        first, last = date(2024, 2, 2), date(2024, 2, 5)
        with patch("loaders.load_table", side_effect=lambda url, columns, *_: {
            column: [(first, 16.0), (last, 16.0)] for column in columns
        }) as fetch, patch("loaders.load_ruonia", return_value=[(first, 15.94, last)]):
            result = load_cbr_rate_observations(first, last)
        self.assertEqual(len(result), 14)
        self.assertEqual(result["cbr.ruonia"], [(first, 15.94, last)])
        self.assertEqual(result["cbr.key_rate"], [(first, 16.0, first), (last, 16.0, last)])
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [KEY_RATE_URL, OFZ_CURVE_URL])
        self.assertEqual(fetch.call_args_list[1].args[1], tuple(CURVE_TENORS))

    def test_ruonia_keeps_friday_observation_and_monday_publication_distinct(self):
        friday, monday = date(2024, 2, 9), date(2024, 2, 12)
        row = ['09.02.2024', '15,94', *['0'] * 7, 'Стандартный', '12.02.2024']
        html = markup([RUONIA_HEADERS], [row])
        self.assertEqual(parse_ruonia(html), {friday: (15.94, monday)})
        row[-1] = '08.02.2024'
        with self.assertRaises(ValueError):
            parse_ruonia(markup([RUONIA_HEADERS], [row]))
