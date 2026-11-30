"""Проверки выбора выпуска STEO без обращения к сети."""

import io
import unittest
from datetime import date
from unittest.mock import patch

from api import check_coverage, get_market_data
from snapshots import build_snapshot
from steo_releases import NoSteoRelease, _archive_releases, get_steo_release


class SteoReleaseTests(unittest.TestCase):
    def setUp(self):
        """Подставляет архив с двумя выпусками на границе года."""
        archive = b"""
            <tr><td>January 2027</td><td>1/12/2027</td><td></td>
                <td><a href="archives/jan27_base.xlsx">Excel</a></td></tr>
            <tr><td>December 2026</td><td>12/8/2026</td><td></td>
                <td><a href="archives/dec26_base.xlsx">Excel</a></td></tr>
        """
        _archive_releases.cache_clear()
        self.addCleanup(_archive_releases.cache_clear)
        self.enterContext(patch("steo_releases.urlopen", side_effect=lambda *a, **kw: io.BytesIO(archive)))

    def test_release_day(self):
        """Новый выпуск доступен с даты публикации."""
        self.assertEqual(get_steo_release(date(2027, 1, 11))["edition"], "dec26")
        self.assertEqual(get_steo_release(date(2027, 1, 12))["edition"], "jan27")
        with self.assertRaises(NoSteoRelease):
            get_steo_release(date(2026, 12, 7))

    def test_snapshot_uses_assessment_date(self):
        """Исторический интервал ограничивает наблюдения, а выпуск определяет дата оценки."""
        series_id = "eia.steo.world_supply"
        start, cutoff = date(2026, 11, 1), date(2027, 1, 12)
        with patch("snapshots.load_observations", return_value=[(start, 100.0, cutoff)]) as loader:
            result = build_snapshot([series_id], start, cutoff, through=start)["series"][series_id]
            coverage = check_coverage([series_id], start.isoformat(), cutoff.isoformat())
        self.assertEqual(loader.call_args_list[0].args[1]["params"]["edition"], "jan27")
        self.assertTrue(result["source_url"].endswith("/archives/jan27_base.xlsx"))
        self.assertEqual(result["published_at"], "2027-01-12")
        self.assertEqual(result["observations"][0]["available_at"], "2027-01-12")
        self.assertEqual(coverage["series"][series_id]["count"], 1)

    def test_archive_failure(self):
        """Ошибка архива отличается от отсутствия выпуска на дату оценки."""
        series_id = "eia.steo.world_consumption"
        result = get_market_data([series_id], "2026-12-01", "2026-12-07")
        self.assertEqual(result["error"]["code"], "no_data_as_of")
        _archive_releases.cache_clear()
        with patch("steo_releases.urlopen", side_effect=TimeoutError):
            result = check_coverage([series_id], "2026-12-01", "2026-12-07")
        self.assertEqual(result["series"][series_id]["status"], "source_error")
