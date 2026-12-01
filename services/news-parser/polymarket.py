"""Archive Polymarket in the news PostgreSQL and index market questions as hypotheses."""

import json
import os
import random
import re
import sys
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import psycopg
from psycopg.types.json import Jsonb

from master_parser import Master_Parser

API = "https://gamma-api.polymarket.com"
DEADLINE = re.compile(
    r"\s+(?:by|before|through)\s+(?=(?:(?:the )?end of|20\d\d|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*)\b).*", re.I)
TOPICS = [re.compile(pattern, re.I) for pattern in (
    r"\b(?:cease[ -]?fire|truce|armistice|peace (?:deal|talks|agreement|treaty)|peacekeeping)\b",
    r"\b(?:inva(?:de|des|sion)|military|armed conflict|troops?|blockade|war|withdrawal|airstrikes?|sanctions?|territorial control|under .+? control)\b",
    r"\b(?:presiden\w*|prime minister|head of state|regime|election|diplomatic|summit|treaty|leader(?:ship)?)\b",
)]
LOCK = 754_815_037  # serialize feed refresh and rotation, even across processes


def _dsn(dsn=None):
    value = dsn or os.getenv("POLYMARKET_DATABASE_URL") or os.getenv("DISCOVERY_NEWS_DSN") or os.getenv("DATABASE_URL")
    if not value:
        raise ValueError("Set POLYMARKET_DATABASE_URL to the shared news PostgreSQL DSN")
    return value


def fetch(path, **params):
    url = API + path + ("?" + urlencode(params) if params else "")
    with urlopen(Request(url, headers={"User-Agent": "ScenarioDiscovery/1.0", "Accept": "application/json"}), timeout=20) as response:
        return json.load(response)


def _active_market(market, now):
    if (not isinstance(market, dict) or not market.get("id") or market.get("closed")
            or not market.get("active") or not isinstance(market.get("question"), str)
            or not market["question"].strip()):
        return False
    try:
        return datetime.fromisoformat(market["endDate"].replace("Z", "+00:00")) > now
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def _news_items(events, observed_at):
    """Index questions, not predictions or claims that the event happened."""
    for event in events:
        for market in event["markets"]:
            if not _active_market(market, observed_at):
                continue
            question = " ".join(market["question"].split())[:500]
            event_title = " ".join(event["title"].split())[:500]
            # Keep the canonical key tied to the market ID, not to the editable question/slug.
            url = f"https://gamma-api.polymarket.com/markets/{quote(str(market['id']), safe='')}"
            yield {"source": "Polymarket (вопрос рынка)", "link": url,
                   "title": "Гипотеза рынка Polymarket: " + question,
                   "text": "Гипотетический вопрос рынка, не сообщение о произошедшем событии. "
                           + event_title + ". " + question,
                   "summary": "Рынок прогнозов; исход не известен.",
                   "date": observed_at, "language": "ru", "category": "prediction_market"}


def refresh_markets(dsn=None):
    """Store the latest top-50 feed and index eligible questions in the same DB."""
    with psycopg.connect(_dsn(dsn), connect_timeout=8) as db:
        state = db.execute("SELECT finished FROM polymarket_sync_state WHERE id=1").fetchone()
        now = datetime.now(UTC)
        if state and timedelta(0) <= now - state[0] < timedelta(minutes=30):
            return
        db.commit()  # do not hold a transaction during the remote HTTP requests
        try:
            tag = fetch("/tags/slug/geopolitics")
            events = fetch("/events", tag_id=tag["id"], active="true", closed="false",
                           order="volume", ascending="false", limit=50)
            if not isinstance(events, list) or any(
                not isinstance(e, dict) or not e.get("id") or not isinstance(e.get("title"), str)
                or not isinstance(e.get("markets"), list) for e in events
            ):
                raise ValueError("Некорректная лента Polymarket")
        except (OSError, KeyError, ValueError) as error:
            if not state:
                raise
            print(f"Polymarket: обновление не удалось ({error}); используется снимок от "
                  f"{state[0]:%Y-%m-%d %H:%M UTC}.", file=sys.stderr)
            return
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            current = db.execute("SELECT finished FROM polymarket_sync_state WHERE id=1").fetchone()
            now = datetime.now(UTC)
            if current and timedelta(0) <= now - current[0] < timedelta(minutes=30):
                return
            db.execute("UPDATE polymarket_events SET in_feed=false WHERE in_feed")
            for event in events:
                db.execute("""INSERT INTO polymarket_events(event_id,payload,in_feed,last_seen)
                    VALUES (%s,%s,true,%s)
                    ON CONFLICT(event_id) DO UPDATE SET payload=EXCLUDED.payload,
                      in_feed=true,last_seen=EXCLUDED.last_seen""",
                    (str(event["id"]), Jsonb(event), now))
            # Master_Parser preserves news revisions, exact dedup and source-level semantics.
            Master_Parser(_dsn(dsn), [])._save(db, list(_news_items(events, now)))
            db.execute("""INSERT INTO polymarket_sync_state(id,finished) VALUES (1,%s)
                ON CONFLICT(id) DO UPDATE SET finished=EXCLUDED.finished""", (now,))


def global_markets(dsn=None):
    refresh_markets(dsn)
    with psycopg.connect(_dsn(dsn), connect_timeout=8) as db:
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            events = [row[0] for row in db.execute("SELECT payload FROM polymarket_events WHERE in_feed")]
            candidates = []
            now = datetime.now(UTC)
            for event in events:
                for market in event["markets"]:
                    if not _active_market(market, now) or not market.get("acceptingOrders"):
                        continue
                    outcomes = market.get("outcomes")
                    if isinstance(outcomes, str):
                        try:
                            outcomes = json.loads(outcomes)
                        except ValueError:
                            continue
                    if outcomes not in (["Yes", "No"], ["No", "Yes"]):
                        continue
                    subject = event["title"] + " " + market["question"]
                    priority = next((i for i, topic in enumerate(TOPICS) if topic.search(subject)), None)
                    if priority is not None:
                        candidates.append((priority, event["id"],
                                           {"id": str(market["id"]), "question": market["question"]}))
            if not candidates:
                return []
            last = dict(db.execute("SELECT key,last_round FROM polymarket_rotation"))
            current = max(last.values(), default=0) + 1
            options = []
            for priority, event_id, market in candidates:
                question = DEADLINE.sub("", market["question"].casefold())
                question = re.sub(r"\bcease[ -]?fire(?: agreement| deal)?\b", "ceasefire", question)
                keys = (f"event:{event_id}", "topic:" + " ".join(re.findall(r"\w+", question)))
                last_round = max(last.get(key, 0) for key in keys)
                options.append((last_round, priority, keys, market))
            selected, used = [], set()
            random.SystemRandom().shuffle(options)
            for _, _, keys, market in sorted(options, key=lambda o: (o[0], o[1])):
                if used.isdisjoint(keys):
                    selected.append(market)
                    used.update(keys)
                    if len(selected) == 2:
                        break
            for key in used:
                db.execute("""INSERT INTO polymarket_rotation(key,last_round) VALUES (%s,%s)
                    ON CONFLICT(key) DO UPDATE SET last_round=EXCLUDED.last_round""", (key, current))
            return selected


if __name__ == "__main__":
    while True:
        try:
            refresh_markets()
        except (OSError, ValueError, KeyError, psycopg.Error) as error:
            print(f"Polymarket: {error}", file=sys.stderr, flush=True)
            if "--watch" not in sys.argv:
                raise SystemExit(1)
        if "--watch" not in sys.argv:
            break
        time.sleep(1800)
