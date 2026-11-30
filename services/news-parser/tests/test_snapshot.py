import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import refresh_snapshot as snapshot


class SnapshotTests(unittest.TestCase):
    def test_first_collection_then_cached_read_and_failed_update(self):
        article = {"source": "test", "date": datetime.now(UTC), "link": "https://example.org/news",
                   "title": "Новость", "text": "Описание"}
        with tempfile.TemporaryDirectory() as tmp, patch.object(snapshot, "DATA", Path(tmp)), \
                patch.object(snapshot, "ALL_PARSERS", [snapshot.RSSParser("test", [])]), \
                patch.object(snapshot, "fetch", return_value=[article]) as fetch:
            snapshot.refresh()
            snapshot.refresh()
            self.assertEqual(fetch.call_count, 1)
            path = Path(tmp, "latest.json")
            self.assertEqual(json.loads(path.read_text(encoding="utf8"))[0]["source_url"], article["link"])
            before = path.read_bytes()
            with snapshot.sqlite3.connect(Path(tmp, "refresh.sqlite3")) as db:
                db.execute("UPDATE refresh_state SET finished=0")
            db.close()
            fetch.return_value = []
            with self.assertRaises(ValueError):
                snapshot.refresh()
            self.assertEqual(path.read_bytes(), before)
