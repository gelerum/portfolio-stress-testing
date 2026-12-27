"""Explicit, offline-at-execution import of pinned author-archive GPR daily vintages.

A filename or Git commit date does NOT prove public availability. Use a public
GitHub push event for the exact commit on master or, failing that, the first
observed retrieval time. Date-only readers see the release the following UTC day.
No internet access happens during a scenario calculation.
"""

import argparse
import hashlib
import json
import os
import re
from datetime import UTC, date, datetime, timedelta
from math import isfinite
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import xlrd

SERIES_ID = "gpr.global.daily"
OWNER = "iacoviel/iacoviel.github.io"
PATH = "gpr_archive_files/data_gpr_daily_recent_{}.xls"
HEADER = ("DAY", "N10D", "GPRD", "GPRD_ACT", "GPRD_THREAT")
GPR_CATALOG = {SERIES_ID: {
    "provider": "gpr_author_archive", "description": "Глобальный дневной Recent Geopolitical Risk Index",
    "source_url": "https://www.matteoiacoviello.com/gpr.htm", "unit": "index", "frequency": "daily",
    "params": {"column": "GPRD", "availability": "public_push_or_retrieval_next_utc_day",
               "license": "CC BY 4.0", "authors": "Dario Caldara and Matteo Iacoviello"},
}}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        return None


def utc_now():
    return datetime.now(UTC)


def download(url, limit):
    host = urlsplit(url).hostname
    if urlsplit(url).scheme != "https" or host not in {"api.github.com", "raw.githubusercontent.com"}:
        raise ValueError("GPR source must be the author archive over HTTPS")
    with build_opener(NoRedirect()).open(
        Request(url, headers={"User-Agent": "t-simulation-market-data", "Accept": "application/json"}),
        timeout=30,
    ) as response:
        if response.geturl() != url:
            raise ValueError("unexpected GPR source redirect")
        content = response.read(limit + 1)
    if len(content) > limit:
        raise ValueError("GPR source exceeds the size limit")
    return content


def parse_workbook(raw, release_day):
    if not raw.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
        raise ValueError("GPR is not a legacy Excel workbook")
    try:
        workbook = xlrd.open_workbook(file_contents=raw, on_demand=True)
        if workbook.nsheets != 1:
            raise ValueError("GPR workbook must have one sheet")
        sheet = workbook.sheet_by_index(0)
        if (sheet.ncols < len(HEADER) or sheet.ncols > 120 or not 1 < sheet.nrows <= 20000
                or tuple(sheet.row_values(0)[:len(HEADER)]) != HEADER):
            raise ValueError("unexpected GPR workbook columns or row count")
        points, previous = [], None
        for index in range(1, sheet.nrows):
            raw_day, raw_value = sheet.cell_value(index, 0), sheet.cell_value(index, 2)
            if not isinstance(raw_day, str) or not re.fullmatch(r"\d{8}", raw_day):
                raise ValueError("invalid GPR observation date")
            day = datetime.strptime(raw_day, "%Y%m%d").date()
            if ((previous is not None and day <= previous) or day > release_day
                    or type(raw_value) not in (int, float) or not isfinite(raw_value)
                    or not 0 <= raw_value <= 1_000_000):
                raise ValueError("invalid GPR observation or chronology")
            previous = day
            if day >= date(2022, 1, 1):
                points.append((day, float(raw_value)))
        if not points:
            raise ValueError("GPR release contains no observations since 2022")
        return points
    except (xlrd.XLRDError, IndexError, TypeError, OverflowError) as exc:
        raise ValueError("invalid GPR workbook") from exc


def publication_evidence(sha, release_day, retrieved_at):
    """Use GitHub's server-dated public master push; otherwise date first retrieval."""
    endpoint = f"https://api.github.com/repos/{OWNER}/events?per_page=100"
    matches = []
    try:
        for page in range(1, 4):
            events = json.loads(download(f"{endpoint}&page={page}", 2 * 1024 * 1024))
            if not isinstance(events, list):
                raise TypeError("unexpected GitHub events response")
            for event in events:
                if (event.get("type") != "PushEvent" or event.get("public") is not True
                        or event.get("repo", {}).get("name") != OWNER
                        or event.get("payload", {}).get("ref") != "refs/heads/master"
                        or event.get("payload", {}).get("head") != sha):
                    continue
                timestamp = datetime.fromisoformat(event["created_at"])
                if timestamp.tzinfo is None:
                    continue
                published = timestamp.astimezone(UTC)
                if not release_day <= published.date() or published > retrieved_at:
                    continue
                matches.append((published, str(event["id"])))
            if len(events) < 100:
                break
    except OSError:
        pass  # The raw workbook was retrieved; use that later, safe date instead.
    if matches:
        published, event_id = min(matches)
        return published, {"kind": "github_public_master_push", "event_id": event_id,
                           "created_at": published.isoformat(), "events_url": endpoint,
                           "retrieved_at": retrieved_at.isoformat()}
    return retrieved_at, {"kind": "first_retrieval", "retrieved_at": retrieved_at.isoformat()}


def load_release(release):
    if not re.fullmatch(r"20\d{6}", release):
        raise ValueError("expected a GPR release day YYYYMMDD")
    release_day = datetime.strptime(release, "%Y%m%d").date()
    if not date(2022, 1, 1) <= release_day <= date.today():
        raise ValueError("GPR release outside supported history")
    name = PATH.format(release)
    endpoint = (f"https://api.github.com/repos/{OWNER}/commits?path={quote(name)}&per_page=1")
    commits = json.loads(download(endpoint, 64 * 1024))
    if not isinstance(commits, list) or not commits:
        raise ValueError("GPR archive release not found")
    commit = commits[0]
    sha, stamp = commit["sha"], commit["commit"]["committer"]["date"]
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("invalid GPR archive commit")
    instant = datetime.fromisoformat(stamp)
    if instant.tzinfo is None:
        raise ValueError("invalid GPR archive commit timestamp")
    source_url = f"https://raw.githubusercontent.com/{OWNER}/{sha}/{name}"
    raw = download(source_url, 5 * 1024 * 1024)
    points = parse_workbook(raw, release_day)
    retrieved_at = utc_now()
    public_at, evidence = publication_evidence(sha, release_day, retrieved_at)
    return version_record(release, sha, instant, source_url, raw, points, public_at, evidence)


def version_record(release, sha, commit_at, source_url, raw, points, public_at, evidence):
    available = public_at.astimezone(UTC).date() + timedelta(days=1)
    spec = {**GPR_CATALOG[SERIES_ID], "source_url": source_url, "published_at": available.isoformat(),
            "params": {**GPR_CATALOG[SERIES_ID]["params"], "release": release, "commit": sha,
                       "sha256": hashlib.sha256(raw).hexdigest(), "commit_utc": commit_at.isoformat(),
                       "publication_evidence": evidence}}
    return {**{key: spec[key] for key in ("provider", "source_url", "unit", "frequency", "params", "published_at")},
            "observations": [[day.isoformat(), value, available.isoformat(), None] for day, value in points]}


def import_releases(path: Path, releases):
    """Merge exact releases atomically into a core archive; never replace old vintages."""
    if not releases or len(releases) != len(set(releases)):
        raise ValueError("expected distinct GPR releases")
    return merge_releases(path, [load_release(release) for release in releases])


def merge_releases(path: Path, loaded):
    """Store validated GPR versions under the common Market Data write lock."""
    from history import archive_write_lock

    with archive_write_lock(path):
        return _merge_releases(path, loaded)


def _merge_releases(path, loaded):
    from history import HISTORY_START, _write_history

    with path.open(encoding="utf-8") as file:
        stat = os.fstat(file.fileno())
        archive = json.load(file)
    if (archive["schema_version"] != 1 or archive["start"] != HISTORY_START.isoformat()
            or "fred.brent_spot" not in archive["series"]):
        raise ValueError("GPR import requires a core Market Data archive")
    through = date.fromisoformat(archive["through"])
    existing = archive["series"].get(SERIES_ID, [])
    if any(v.get("params", {}).get("publication_evidence", {}).get("kind") not in
           {"github_public_master_push", "first_retrieval"} for v in existing):
        raise ValueError("legacy GPR availability is not evidenced; quarantine old versions first")
    known = {version["params"]["release"]: version for version in existing}
    for version in loaded:
        old = known.get(version["params"]["release"])
        if old is not None:
            # The public event can expire from GitHub's short-lived event feed.
            # Keep the original availability only for identical pinned data.
            same_bytes = (old["source_url"] == version["source_url"]
                          and old["params"]["sha256"] == version["params"]["sha256"]
                          and [(r[0], r[1], r[3]) for r in old["observations"]]
                          == [(r[0], r[1], r[3]) for r in version["observations"]])
            if not same_bytes:
                raise ValueError("existing GPR release has changed")
            continue
        if version["published_at"] > through.isoformat():
            raise ValueError("GPR release is newer than the archive cutoff")
        known[version["params"]["release"]] = version
    versions = sorted(known.values(), key=lambda row: row["published_at"], reverse=True)
    if len({row["published_at"] for row in versions}) != len(versions):
        raise ValueError("two GPR versions share an availability date")
    current = path.stat()
    if ((current.st_dev, current.st_ino, current.st_ctime_ns, current.st_size)
            != (stat.st_dev, stat.st_ino, stat.st_ctime_ns, stat.st_size)):
        raise ValueError("Market Data archive changed during GPR import")
    archive["series"][SERIES_ID] = versions
    _write_history(path, through, archive["series"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--release", action="append", required=True, help="Archived release YYYYMMDD; repeatable")
    args = parser.parse_args()
    import_releases(args.archive, args.release)


if __name__ == "__main__":
    main()
