import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scenario_discovery.scenarios.global_events import political_events

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "news-parser"))
from polymarket import global_markets


class PoliticalTranslationTests(unittest.TestCase):
    def test_selects_conflict_and_ceasefire_before_translation(self):
        titles = ["Trade volume", "Election results", "Military withdrawal", "Ceasefire by 2030"]
        events = [{"id": str(i), "title": title, "markets": [
            {"id": str(i), "active": True, "acceptingOrders": True, "endDate": "2099-01-01T00:00:00Z",
             "outcomes": '["Yes","No"]', "question": title + "?"}]} for i, title in enumerate(titles)]
        with tempfile.TemporaryDirectory() as tmp, patch("polymarket.fetch", side_effect=[{"id": "geo"}, events]) as api:
            history = Path(tmp) / "history.sqlite3"
            markets = global_markets(history)
            self.assertEqual(global_markets(history)[0]["id"], "1")
            self.assertEqual(api.call_count, 2)
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(history)) as db:
                db.execute("UPDATE sync_state SET finished=0")
                db.commit()
            api.side_effect = OSError("offline")
            self.assertEqual(len(global_markets(history)), 2)
            api.side_effect = [{"id": "geo"}, events[-1:]]
            self.assertEqual([m["id"] for m in global_markets(history)], ["3"])
            with closing(sqlite3.connect(history)) as db:
                self.assertEqual(db.execute("SELECT count(*),sum(in_feed) FROM events").fetchone(), (4, 1))
        self.assertEqual([m["id"] for m in markets], ["3", "2"])
        first = [{"id": "2", "translation": "Вывод войск"},
                 {"id": "3", "translation": "Будет ли перемирие к 2030 году?"}]
        second = [{"id": "3", "translation": "Заключение перемирия к 2030 году"}]
        with patch("scenario_discovery.scenarios.global_events.request_scenarios", side_effect=[first, second]):
            self.assertEqual(political_events(markets), [second[0]["translation"], first[0]["translation"]])
