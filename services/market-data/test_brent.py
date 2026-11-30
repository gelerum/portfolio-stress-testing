"""Проверяет даты публикации и валидацию наблюдений Brent."""

import io
import unittest
from urllib.parse import parse_qs
from unittest.mock import patch
from zipfile import ZipFile

from alfred_data import _archive_info
from api import check_coverage, get_market_data


SERIES = "fred.brent_spot"
FORM = b"""
    <input id="form_obs_start_date" value="1987-05-20">
    <input id="form_obs_end_date" value="2026-02-23">
    <select id="form_selected_vintage_dates">
        <option value="2026-02-19">2026-02-19</option>
        <option value="2026-02-25">2026-02-25</option>
    </select>
"""


def archive(rows):
    """Собирает ответ ALFRED из строк с датами публикации."""
    buffer = io.BytesIO()
    header = "period_start_date,DCOILBRENTEU,realtime_start_date,realtime_end_date\n"
    with ZipFile(buffer, "w") as zipped:
        zipped.writestr("obs._by_real-time_period.csv", header + rows)
    buffer.seek(0)
    return buffer


class BrentTest(unittest.TestCase):
    def setUp(self):
        _archive_info.cache_clear()
        self.addCleanup(_archive_info.cache_clear)

    def test_as_of_and_publication_date(self):
        rows = "2026-02-17,69.77,2026-02-19,\n"
        with patch("alfred_data.urlopen", side_effect=[io.BytesIO(FORM), archive(rows)]) as request:
            snapshot = get_market_data([SERIES], "2026-02-17", "2026-02-24")
        fields = parse_qs(request.call_args.kwargs["data"].decode())
        self.assertEqual(fields["form[entered_vintage_dates]"], ["2026-02-19"])
        brent = snapshot["series"][SERIES]
        self.assertEqual(brent["params"]["vintage_date"], "2026-02-24")
        self.assertEqual(brent["observations"], [
            {"date": "2026-02-17", "value": 69.77, "available_at": "2026-02-19"},
        ])

    def test_invalid_observations(self):
        valid = "2026-02-17,69.77,2026-02-19,\n"
        for invalid in (valid, "2026-02-18,NaN,2026-02-19,\n", "2026-02-23,71.90,2026-02-25,\n"):
            with self.subTest(row=invalid):
                def urlopen(url, *, timeout, data=None):
                    return io.BytesIO(FORM) if data is None else archive(valid + invalid)

                with patch("alfred_data.urlopen", side_effect=urlopen):
                    with self.assertRaises(ValueError):
                        get_market_data([SERIES], "2026-02-17", "2026-02-24")
                    coverage = check_coverage([SERIES], "2026-02-17", "2026-02-24")
                self.assertEqual(coverage["series"][SERIES]["status"], "source_error")

    def test_after_latest_release(self):
        rows = "2026-02-23,71.90,2026-02-25,\n"
        with patch("alfred_data.urlopen", side_effect=[io.BytesIO(FORM), archive(rows)]) as request:
            snapshot = get_market_data([SERIES], "2026-02-23", "2026-02-27")
        fields = parse_qs(request.call_args.kwargs["data"].decode())
        self.assertEqual(fields["form[entered_vintage_dates]"], ["2026-02-25"])
        self.assertEqual(fields["form[obs_end_date]"], ["2026-02-23"])
        self.assertEqual(snapshot["series"][SERIES]["observations"][0]["value"], 71.90)
