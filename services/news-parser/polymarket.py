"""Read open binary markets from distinct Polymarket geopolitics events."""
import json
import random
import re
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API = "https://gamma-api.polymarket.com"
HISTORY = Path(__file__).resolve().parent / "data/polymarket-history.sqlite3"
DEADLINE = re.compile(
    r"\s+(?:by|before|through)\s+(?=(?:(?:the )?end of|20\d\d|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*)\b).*", re.I)

# Within the geopolitics feed, favour diplomacy and armed conflicts over
# general political markets. Volume breaks ties within each priority.
TOPICS = [re.compile(pattern, re.I) for pattern in (
    r"\b(?:cease[ -]?fire|truce|armistice|peace (?:deal|talks|agreement|treaty)|peacekeeping)\b",
    r"\b(?:inva(?:de|des|sion)|military|armed conflict|troops?|blockade|war|withdrawal|airstrikes?|sanctions?|territorial control|under .+? control)\b",
    r"\b(?:presiden\w*|prime minister|head of state|regime|election|diplomatic|summit|treaty|leader(?:ship)?)\b",
)]


def fetch(path, **params):
    url = API + path + ("?" + urlencode(params) if params else "")
    with urlopen(Request(url, headers={"User-Agent": "ScenarioDiscovery/1.0", "Accept": "application/json"}), timeout=20) as response:
        return json.load(response)


def refresh_markets(history=HISTORY):
    """Persist full event payloads (including markets) and the latest feed membership."""
    history.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(history, timeout=60)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, payload TEXT NOT NULL, in_feed INTEGER NOT NULL, last_seen REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS sync_state (id INTEGER PRIMARY KEY, finished REAL NOT NULL)")
            state = db.execute("SELECT finished FROM sync_state WHERE id=1").fetchone()
            if state and 0 <= time.time() - state[0] < 1800:
                return
            try:
                tag = fetch("/tags/slug/geopolitics")
                events = fetch("/events", tag_id=tag["id"], active="true", closed="false",
                               order="volume", ascending="false", limit=50)
                if not isinstance(events, list) or any(not isinstance(e, dict) or not e.get("id")
                        or not isinstance(e.get("title"), str) or not isinstance(e.get("markets"), list)
                        for e in events):
                    raise ValueError("Некорректная лента Polymarket")
            except (OSError, KeyError, ValueError) as error:
                if not state:
                    raise
                print(f"Polymarket: обновление не удалось ({error}); используется снимок от "
                      f"{datetime.fromtimestamp(state[0], UTC):%Y-%m-%d %H:%M UTC}.", file=sys.stderr)
                return
            now = time.time()
            db.execute("UPDATE events SET in_feed=0 WHERE in_feed=1")
            db.executemany("INSERT OR REPLACE INTO events VALUES (?,?,1,?)",
                           [(str(e["id"]), json.dumps(e, ensure_ascii=False), now) for e in events])
            db.execute("INSERT OR REPLACE INTO sync_state VALUES (1,?)", (now,))
    finally:
        db.close()


def global_markets(history=HISTORY):
    refresh_markets(history)
    reader = sqlite3.connect(history)
    try:
        events = [json.loads(row[0]) for row in reader.execute("SELECT payload FROM events WHERE in_feed=1")]
    finally:
        reader.close()
    candidates = []
    for event in events:
        for market in event.get("markets", []):
            if market.get("closed") or not market.get("active") or not market.get("acceptingOrders"):
                continue
            end = market.get("endDate")
            if not end or datetime.fromisoformat(end.replace("Z", "+00:00")) <= datetime.now(UTC):
                continue
            outcomes = market.get("outcomes", [])
            if isinstance(outcomes, str):
                outcomes = json.loads(outcomes)
            if set(outcomes) != {"Yes", "No"} or not market.get("question"):
                continue
            subject = event["title"] + " " + market["question"]
            priority = next((i for i, topic in enumerate(TOPICS) if topic.search(subject)), None)
            if priority is not None:
                candidates.append((priority, event["id"], {"id": str(market["id"]), "question": market["question"]}))
    if not candidates:
        return []
    history.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(history, timeout=60)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS rotation (key TEXT PRIMARY KEY, last_round INTEGER NOT NULL)")
            db.execute("BEGIN IMMEDIATE")
            last = dict(db.execute("SELECT key,last_round FROM rotation"))
            current = max(last.values(), default=0) + 1
            options = []
            for priority, event_id, market in candidates:
                # Treat the same question with another deadline as one topic.
                question = DEADLINE.sub("", market["question"].casefold())
                question = re.sub(r"\bcease[ -]?fire(?: agreement| deal)?\b", "ceasefire", question)
                keys = (f"event:{event_id}", "topic:" + " ".join(re.findall(r"\w+", question)))
                last_round = max(last.get(key, 0) for key in keys)
                options.append((last_round, priority, keys, market))
            selected, used = [], set()
            # Avoid deterministically replaying the volume leaders on a fresh
            # install or when many markets share the same rotation priority.
            random.SystemRandom().shuffle(options)
            for _, _, keys, market in sorted(options, key=lambda o: (o[0], o[1])):
                if used.isdisjoint(keys):
                    selected.append(market)
                    used.update(keys)
                    if len(selected) == 2:
                        break
            db.executemany("INSERT OR REPLACE INTO rotation VALUES (?,?)", [(key, current) for key in used])
        return selected
    finally:
        db.close()


if __name__ == "__main__":
    while True:
        try:
            refresh_markets()
        except (OSError, ValueError, KeyError, sqlite3.Error) as error:
            print(f"Polymarket: {error}", file=sys.stderr, flush=True)
            if "--watch" not in sys.argv:
                raise SystemExit(1)
        if "--watch" not in sys.argv:
            break
        time.sleep(1800)
