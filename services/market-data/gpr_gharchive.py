"""Import selected historical GPR vintages from a public GH Archive hourly shard.

The operator supplies release/SHA candidates and a UTC hour, not a publication
claim. Checks bind the archived public push to the file added or updated by
its GitHub commit and the exact Git blob. The bundle preserves the bytes used.
"""

import argparse
import gzip
import hashlib
import json
import re
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryFile
from time import monotonic
from urllib.request import Request, build_opener

from gpr_data import (
    OWNER,
    PATH,
    NoRedirect,
    download,
    merge_releases,
    parse_workbook,
    utc_now,
    version_record,
)

MAX_COMPRESSED = 160 * 1024 * 1024
MAX_EXPANDED = 1024 * 1024 * 1024
MAX_EVENT_LINE = 4 * 1024 * 1024


def _timestamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("GH Archive evidence requires a timezone")
    return stamp.astimezone(UTC)


def _fetch_shard(hour, file):
    url = f"https://data.gharchive.org/{hour:%Y-%m-%d}-{hour.hour}.json.gz"
    hasher, size = hashlib.sha256(), 0
    deadline = monotonic() + 120
    req = Request(url, headers={"User-Agent": "t-simulation-market-data"})
    with build_opener(NoRedirect()).open(req, timeout=30) as response:
        if response.geturl() != url:
            raise ValueError("unexpected GH Archive redirect")
        while data := response.read(1024 * 1024):
            size += len(data)
            if size > MAX_COMPRESSED or monotonic() > deadline:
                raise ValueError("GH Archive shard exceeds the transfer budget")
            hasher.update(data)
            file.write(data)
    file.seek(0)
    return {"url": url, "sha256": hasher.hexdigest(), "bytes": size}


def _events(file, hour, shas, now):
    found = {}
    expanded = 0
    needle = OWNER.encode()
    with gzip.GzipFile(fileobj=file) as records:
        while line := records.readline(MAX_EVENT_LINE + 1):
            expanded += len(line)
            if len(line) > MAX_EVENT_LINE or expanded > MAX_EXPANDED:
                raise ValueError("GH Archive shard exceeds the decompression budget")
            if needle not in line:
                continue
            event = json.loads(line)
            payload = event.get("payload", {})
            sha = payload.get("head")
            if (event.get("type") != "PushEvent" or event.get("public") is not True
                    or event.get("repo", {}).get("name") != OWNER
                    or payload.get("ref") != "refs/heads/master" or sha not in shas):
                continue
            stamp = _timestamp(event["created_at"])
            if stamp.replace(minute=0, second=0, microsecond=0) != hour or stamp > now:
                raise ValueError("public push does not match the requested historical hour")
            if sha in found:
                raise ValueError("more than one public push matches the candidate SHA")
            found[sha] = (line, event, stamp)
    if found.keys() != shas:
        raise ValueError("no matching public master push for one or more requested commits")
    return found


def _release(release, sha, event_record, shard, now):
    line, event, public_at = event_record
    day = datetime.strptime(release, "%Y%m%d").date()
    if public_at.date() < day:
        raise ValueError("public push predates the GPR release day")
    name = PATH.format(release)
    commit_url = f"https://api.github.com/repos/{OWNER}/commits/{sha}"
    raw_commit = download(commit_url, 1024 * 1024)
    commit = json.loads(raw_commit)
    parents = commit["parents"]
    if (commit["sha"] != sha or not parents
            or parents[0]["sha"] != event["payload"]["before"]):
        raise ValueError("commit SHA or first parent differs from the logged push")
    files = [entry for entry in commit["files"] if entry["filename"] == name
             and entry["status"] in {"added", "modified"}]
    if len(files) != 1:
        raise ValueError("public push does not establish addition or update of the exact GPR workbook")
    source_url = f"https://raw.githubusercontent.com/{OWNER}/{sha}/{name}"
    workbook = download(source_url, 5 * 1024 * 1024)
    # SHA-1 here only checks Git's own object identifier; the bundle also pins SHA-256.
    blob = hashlib.sha1(f"blob {len(workbook)}\0".encode() + workbook, usedforsecurity=False).hexdigest()
    if blob != files[0]["sha"]:
        raise ValueError("GPR workbook does not match the published Git blob")
    commit_at = _timestamp(commit["commit"]["committer"]["date"])
    proof = {"kind": "github_public_master_push", "capture": "gharchive", "event_id": str(event["id"]),
             "created_at": public_at.isoformat(), "retrieved_at": now.isoformat(),
             "shard_url": shard["url"], "shard_sha256": shard["sha256"],
             "event_sha256": hashlib.sha256(line).hexdigest(), "git_blob": blob, "file_status": files[0]["status"]}
    version = version_record(release, sha, commit_at, source_url, workbook,
                             parse_workbook(workbook, day), public_at, proof)
    artifacts = {f"{release}-event.jsonl": line, f"{release}-commit.json": raw_commit, Path(name).name: workbook}
    return version, artifacts


def import_hour(archive, output, hour, candidates, *, expected_shard_sha256=None):
    if not candidates or len(candidates) > 16 or len(set(candidates.values())) != len(candidates):
        raise ValueError("provide up to 16 distinct releases with distinct commit SHAs")
    if archive is not None and len(candidates) != 1:
        raise ValueError("date-only import accepts one candidate per hour; use evidence-only for multiple")
    now = utc_now()
    if (hour.tzinfo != UTC or hour.minute or hour.second or hour.microsecond
            or not date(2022, 1, 1) <= hour.date() or hour > now):
        raise ValueError("request a historical UTC hour from 2022 onward")
    for release, sha in candidates.items():
        if (not re.fullmatch(r"20\d{6}", release) or not re.fullmatch(r"[0-9a-f]{40}", sha)
                or not date(2022, 1, 1) <= datetime.strptime(release, "%Y%m%d").date() <= hour.date()):
            raise ValueError("invalid or inconsistent release/SHA candidate")
    if output.exists():
        raise FileExistsError(output)
    with TemporaryFile() as file:
        shard = _fetch_shard(hour, file)
        if expected_shard_sha256 is not None and shard["sha256"] != expected_shard_sha256:
            raise ValueError("GH Archive shard SHA-256 differs from the expected capture")
        events = _events(file, hour, set(candidates.values()), now)
    versions, artifacts = [], {}
    for release, sha in candidates.items():
        version, release_files = _release(release, sha, events[sha], shard, now)
        versions.append(version)
        artifacts.update(release_files)
    manifest = {"schema_version": 1, "shard": shard, "status": "source_checked_not_human_approved",
                "releases": [{"available_at": v["published_at"], "source_url": v["source_url"],
                              "rows": len(v["observations"]), **v["params"]} for v in versions],
                "artifacts_sha256": {name: hashlib.sha256(raw).hexdigest() for name, raw in artifacts.items()}}
    # Keep auditable evidence even if the date-only archive cannot admit this version.
    output.mkdir(parents=True, exist_ok=False)
    for name, raw in artifacts.items():
        (output / name).write_bytes(raw)
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    if archive is not None:
        merge_releases(archive, versions)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--archive", type=Path, help="Import one candidate into this Market Data archive")
    mode.add_argument("--evidence-only", action="store_true", help="Check candidates without modifying any archive")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--hour", type=lambda text: datetime.strptime(text, "%Y-%m-%dT%H").replace(tzinfo=UTC),
                        required=True, help="UTC YYYY-MM-DDTHH; one explicitly selected shard per call")
    parser.add_argument("--candidate", action="append", required=True, help="YYYYMMDD=commit-sha; repeatable")
    parser.add_argument("--expected-shard-sha256")
    args = parser.parse_args()
    candidates = dict(item.split("=", 1) for item in args.candidate)
    if len(candidates) != len(args.candidate):
        parser.error("duplicate release candidate")
    result = import_hour(args.archive, args.output, args.hour, candidates,
                         expected_shard_sha256=args.expected_shard_sha256)
    print(json.dumps({"output": str(args.output), "status": result["status"],
                      "releases": [v["release"] for v in result["releases"]]}))


if __name__ == "__main__":
    main()
