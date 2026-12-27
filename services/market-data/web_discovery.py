"""SearXNG discovery and verified publication of versioned Market Data references."""

import argparse
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Lock, Thread
from time import monotonic
from urllib.parse import urlsplit

import requests

DATASET = "eia.maghreb_europe.reference_capacity"
LIMIT = 2_000_000


class ReferenceUnavailable(ValueError):
    """The verified editions do not exist at the requested cutoff."""


@dataclass(frozen=True)
class Edition:
    url: str
    sha256: str
    date: str
    table: int
    bcf_per_year: int
    query: str


# Independently reviewed extraction contract. Search cannot set URLs, values,
# units, source identities or dates of availability in this contract.
EDITIONS = (
    Edition("https://www.eia.gov/international/content/analysis/countries_long/Algeria/algeria.pdf",
            "082f958c0da1aeb4396e7730357751e625d725e63a75173cc39588ed0109462a", "2025-06-05", 4, 359,
            'site:eia.gov Algeria 2025 "country analysis brief" Maghreb filetype:pdf'),
    Edition("https://www.eia.gov/international/content/analysis/countries_long/algeria/archive/pdf/algeria_2023.pdf",
            "e44b313e6202c9d82088124e9b5f8ee6627b24a6cc203ddde6ace48b929b63d1", "2023-03-02", 6, 424,
            'site:eia.gov Algeria 2023 "country analysis brief" Maghreb filetype:pdf'),
)


def fetch(url, *, params=None, headers=None):
    # Search credentials must never follow redirects, go through an environment
    # proxy or accompany a download from a primary source.
    try:
        with requests.Session() as session:
            if headers:
                session.trust_env = False
            with session.get(url, params=params, headers=headers, timeout=(5, 12), stream=True,
                             allow_redirects=False) as response:
                return _bounded_body(response)
    except requests.RequestException:
        raise ValueError("Upstream request failed") from None


def _bounded_body(response):
    if response.status_code != 200:
        raise ValueError(f"Upstream HTTP {response.status_code}")
    raw = bytearray()
    for block in response.iter_content(chunk_size=32_768):
        raw.extend(block)
        if len(raw) > LIMIT:
            raise ValueError("Upstream response exceeds size limit")
    return bytes(raw)


def searxng_config(base_url, key, auth):
    if not base_url or not key:
        raise ValueError("Set SEARXNG_URL and SEARXNG_API_KEY")
    parsed = urlsplit(base_url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment
            or any(char.isspace() for char in base_url)):
        raise ValueError("SEARXNG_URL must be an HTTP(S) base URL without credentials or query")
    if not key.isascii() or not all(33 <= ord(char) <= 126 for char in key):
        raise ValueError("Invalid SearXNG API key format")
    if auth == "x-api-key":
        headers = {"X-API-Key": key}
    elif auth == "bearer":
        headers = {"Authorization": f"Bearer {key}"}
    else:
        raise ValueError("SEARXNG_AUTH must be x-api-key or bearer")
    return base_url.rstrip("/") + "/search", headers


def searxng_links(query, endpoint, headers, *, download=fetch):
    result = json.loads(download(endpoint, params={"q": query, "format": "json"}, headers=headers))
    if not isinstance(result, dict) or not isinstance(result.get("results"), list):
        raise TypeError("Invalid SearXNG search response")
    return {item["url"].split("#", 1)[0] for item in result["results"]
            if isinstance(item, dict) and isinstance(item.get("url"), str)}


def verify(edition, raw):
    if (len(raw) > LIMIT or not raw.startswith(b"%PDF-")
            or hashlib.sha256(raw).hexdigest() != edition.sha256):
        raise ValueError(f"Primary PDF does not match the reviewed edition {edition.date}")
    return raw


def discover_and_publish(path, base_url, key, *, auth="x-api-key", download=fetch, clock=lambda: datetime.now(UTC)):
    endpoint, headers = searxng_config(base_url, key, auth)
    checked = []
    current = EDITIONS[0]
    links = searxng_links(current.query, endpoint, headers, download=download)
    # The search index spells the current PDF with an uppercase extension.
    if not links.intersection({current.url, current.url.removesuffix(".pdf") + ".PDF"}):
        raise ValueError(f"SearXNG did not return the reviewed EIA source for {current.date}")
    # The archive edition is not indexed. Fetch it only from the reviewed EIA
    # archive after locating the publication family, never from a search result.
    for edition in EDITIONS:
        checked.append((edition, verify(edition, download(edition.url))))
    retrieved = clock().astimezone(UTC)
    known = max(retrieved.date(), *(date.fromisoformat(item.date) for item, _ in checked)) + timedelta(days=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS verified_references (
            dataset TEXT NOT NULL, sha256 TEXT NOT NULL, retrieved_at TEXT NOT NULL,
            available_from TEXT NOT NULL, source BLOB NOT NULL, PRIMARY KEY (dataset, sha256))""")
        db.executemany("INSERT INTO verified_references VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                       [(DATASET, item.sha256, retrieved.isoformat(), known.isoformat(), raw) for item, raw in checked])
    return read_reference(path, known)


# Reviewed raw Wayback captures of the original EIA publication URLs. Dates
# are from the independent archive, not printed PDF dates or HTTP headers.
HISTORICAL_CAPTURES = {
    "082f958c0da1aeb4396e7730357751e625d725e63a75173cc39588ed0109462a": ("20250707112646", "algeria.PDF"),
    "e44b313e6202c9d82088124e9b5f8ee6627b24a6cc203ddde6ace48b929b63d1": ("20240529190429", "algeria.pdf"),
}


def _capture_evidence(sha):
    stamp, filename = HISTORICAL_CAPTURES[sha]
    url = (f"https://web.archive.org/web/{stamp}id_/https://www.eia.gov/international/"
           f"content/analysis/countries_long/Algeria/{filename}")
    day = datetime.strptime(stamp, "%Y%m%d%H%M%S").date()
    return url, day + timedelta(days=1)


def import_historical(path, *, download=fetch):
    rows = []
    for item in EDITIONS:
        url, available = _capture_evidence(item.sha256)
        rows.append((DATASET, item.sha256, available.isoformat(), verify(item, download(url))))
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS historical_references (
            dataset TEXT NOT NULL, sha256 TEXT NOT NULL, available_from TEXT NOT NULL,
            source BLOB NOT NULL, PRIMARY KEY (dataset, sha256))""")
        db.executemany("INSERT INTO historical_references VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING", rows)
    return read_reference(path, max(date.fromisoformat(row[2]) for row in rows))


def read_reference(path, as_of):
    if not path.is_file():
        raise ReferenceUnavailable("No verified reference archive")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        bound = (DATASET, as_of.isoformat())
        saved = {}
        if "verified_references" in tables:
            saved = {sha: (seen, available, raw, None) for sha, seen, available, raw in db.execute(
                "SELECT sha256, retrieved_at, available_from, source FROM verified_references "
                "WHERE dataset = ? AND available_from <= ?", bound)}
        if "historical_references" in tables:
            for sha, available, raw in db.execute("SELECT sha256, available_from, source FROM historical_references "
                                                  "WHERE dataset = ? AND available_from <= ?", bound):
                if sha not in HISTORICAL_CAPTURES:
                    continue
                url, verified_available = _capture_evidence(sha)
                if available != verified_available.isoformat():
                    raise ValueError("Invalid historical availability")
                saved[sha] = (None, available, raw, url)
    if any(item.sha256 not in saved for item in EDITIONS):
        raise ReferenceUnavailable("Both verified editions are not available at this cutoff")
    observations = []
    for item in EDITIONS:
        seen, available, raw, evidence = saved[item.sha256]
        verify(item, raw)
        verified_day = datetime.fromisoformat(seen).astimezone(UTC).date() if seen else date.fromisoformat(item.date)
        if date.fromisoformat(available) <= max(verified_day, date.fromisoformat(item.date)):
            raise ValueError("Invalid recorded availability")
        observations.append({"edition": item.date, "value": item.bcf_per_year, "source_url": item.url,
                             "table": item.table, "raw_sha256": item.sha256, "retrieved_at": seen,
                             "available_from": available, "availability_evidence_url": evidence})
    return {"dataset": DATASET, "metric": "technical_reference_capacity", "unit": "Bcf/year",
            "route": "Algeria to Spain/Portugal via Morocco", "frequency": "reference_edition",
            "status": "conflicting_published_estimates", "as_of": as_of.isoformat(), "observations": observations}


class ReferenceRecovery:
    """One background recovery per Market Data instance; retries are rate limited."""

    def __init__(self, path, url, key, auth, *, publish=discover_and_publish):
        self.path, self.url, self.key, self.auth = path, url, key, auth
        self.publish = publish
        self.lock = Lock()
        self.running = False
        self.retry_after = 0

    def lookup(self, cutoff):
        try:
            return "available", read_reference(self.path, cutoff)
        except ReferenceUnavailable:
            pass
        try:
            read_reference(self.path, date.max)
        except ReferenceUnavailable:
            pass
        else:
            try:
                return "available", read_reference(self.path, cutoff)
            except ReferenceUnavailable:
                return "after_cutoff", None
        if not self.url or not self.key:
            return "unconfigured", None
        with self.lock:
            if self.running:
                return "pending", None
            if monotonic() < self.retry_after:
                return "failed", None
            self.running = True
            Thread(target=self._recover, name="reference-recovery", daemon=True).start()
        return "pending", None

    def _recover(self):
        try:
            self.publish(self.path, self.url, self.key, auth=self.auth)
        except (ValueError, TypeError, OSError, sqlite3.Error):
            with self.lock:
                self.retry_after = monotonic() + 300
        finally:
            with self.lock:
                self.running = False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--historical-eia", action="store_true", help="Import the two reviewed Wayback captures")
    parser.add_argument("--as-of", type=date.fromisoformat, help="Read an archived reference; omit to discover and publish")
    args = parser.parse_args(argv)
    try:
        if args.historical_eia and args.as_of:
            parser.error("--historical-eia and --as-of are mutually exclusive")
        result = (import_historical(args.archive) if args.historical_eia else
                  read_reference(args.archive, args.as_of) if args.as_of else discover_and_publish(
            args.archive, os.getenv("SEARXNG_URL"), os.getenv("SEARXNG_API_KEY"),
            auth=os.getenv("SEARXNG_AUTH", "x-api-key")))
    except (TypeError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
