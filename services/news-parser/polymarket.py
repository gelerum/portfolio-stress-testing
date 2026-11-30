"""Read open binary markets from distinct Polymarket geopolitics events."""
import json
import random
import re
import sqlite3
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


def global_markets(history=HISTORY):
    tag = fetch("/tags/slug/geopolitics")
    events = fetch("/events", tag_id=tag["id"], active="true", closed="false",
                   order="volume", ascending="false", limit=50)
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
    db = sqlite3.connect(history, timeout=10)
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
