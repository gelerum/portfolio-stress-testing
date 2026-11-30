"""Refresh the PyCharm news snapshot using the team's RSS and Telegram readers."""
import json
import os
import sqlite3
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
sys.path.insert(0, str(HERE.parents[1] / "legacy/alpha/parser"))
from sources import ALL_PARSERS
from rss_parser import RSSParser
from telegram_parser import TelegramParser


def fetch(source, since):
    try:
        if isinstance(source, RSSParser):
            reader = RSSParser(source.name, source.feeds, source.language)
            return reader.fetch(since)
        return source.fetch(since, max_pages=1, include_files=False)
    except Exception as error:
        print(f"{source.name}: {type(error).__name__}", flush=True)
        return []


def refresh():
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / "latest.json"
    db = sqlite3.connect(DATA / "refresh.sqlite3", timeout=300)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS refresh_state (id INTEGER PRIMARY KEY, finished REAL)")
        db.execute("BEGIN IMMEDIATE")
        last = db.execute("SELECT finished FROM refresh_state WHERE id=1").fetchone()
        now = datetime.now(UTC)
        if last and path.exists() and 0 <= now.timestamp() - last[0] < 1800:
            print("Новости уже обновлены за последние 30 минут.", flush=True)
            return
        since = now - timedelta(days=14)
        old = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else []
        rows = {r["source_url"]: r for r in old if since <= datetime.fromisoformat(r["published_at"]) <= now}
        sources = [s for s in ALL_PARSERS if isinstance(s, (RSSParser, TelegramParser))]
        count = 0
        with ThreadPoolExecutor(max_workers=12) as pool:
            for items in pool.map(lambda s: fetch(s, since), sources):
                for item in items:
                    date, url = item.get("date"), item.get("link")
                    if not url or not date or date < since or date > datetime.now(UTC):
                        continue
                    rows[url] = {"source_url": url, "source_name": item["source"], "title": item["title"][:500],
                                 "text": (item["text"] or item["summary"] or item["title"])[:3000],
                                 "published_at": date.astimezone(UTC).isoformat()}
                    count += 1
        if not count:
            raise ValueError("Источники не вернули свежих публикаций")
        latest = sorted(rows.values(), key=lambda r: datetime.fromisoformat(r["published_at"]), reverse=True)[:300]
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=DATA, delete=False) as stream:
            json.dump(latest, stream, ensure_ascii=False)
        try:
            os.replace(stream.name, path)
        finally:
            Path(stream.name).unlink(missing_ok=True)
        db.execute("INSERT OR REPLACE INTO refresh_state VALUES (1,?)", (datetime.now(UTC).timestamp(),))
        db.commit()
        print(f"Проверено источников: {len(sources)}. Получено публикаций: {count}. В снимке: {len(latest)}.", flush=True)
    finally:
        db.close()


if __name__ == "__main__":
    refresh()
