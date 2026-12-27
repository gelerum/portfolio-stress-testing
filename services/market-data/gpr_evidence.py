"""Capture expiring GitHub push evidence and independently reconcile pinned GPR workbooks.

This produces an auditable *candidate* evidence bundle, NOT human approval. The
GitHub Events API is short-lived and its JSON is not a cryptographic signature.
"""

import argparse
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from gpr_data import OWNER, PATH, SERIES_ID, download, parse_workbook, utc_now


def _matched_event(event, version, now):
    params = version["params"]
    evidence = params["publication_evidence"]
    if (evidence["kind"] != "github_public_master_push"
            or str(event.get("id")) != evidence["event_id"]
            or event.get("type") != "PushEvent" or event.get("public") is not True
            or event.get("repo", {}).get("name") != OWNER
            or event.get("payload", {}).get("ref") != "refs/heads/master"
            or event.get("payload", {}).get("head") != params["commit"]):
        return False
    stamp = datetime.fromisoformat(event["created_at"])
    if stamp.tzinfo is None or stamp > now or stamp.astimezone(UTC).isoformat() != evidence["created_at"]:
        return False
    return version["published_at"] == (stamp.astimezone(UTC).date() + timedelta(days=1)).isoformat()


def capture(archive_path: Path, output_dir: Path):
    """Require both original source bytes and a still-public, matching push event."""
    archive_bytes = archive_path.read_bytes()
    archive = json.loads(archive_bytes)
    versions = archive["series"][SERIES_ID]
    if not versions or any(v["params"].get("publication_evidence", {}).get("kind")
                           != "github_public_master_push" for v in versions):
        raise ValueError("All GPR releases require public push evidence")
    now = utc_now()
    endpoint = f"https://api.github.com/repos/{OWNER}/events?per_page=100"
    fetched, events = [], []
    for page in range(1, 4):
        url = f"{endpoint}&page={page}"
        raw = download(url, 2 * 1024 * 1024)
        records = json.loads(raw)
        if not isinstance(records, list):
            raise TypeError("Unexpected GitHub event response")
        fetched.append((url, raw))
        events.extend(records)
        if all(any(_matched_event(event, version, now) for event in events) for version in versions):
            break
        if len(records) < 100:
            break
    releases, workbooks = [], []
    for version in versions:
        params = version["params"]
        release = params["release"]
        if not re.fullmatch(r"20\d{6}", release) or not re.fullmatch(r"[0-9a-f]{40}", params["commit"]):
            raise ValueError("Invalid GPR release reference")
        expected_url = f"https://raw.githubusercontent.com/{OWNER}/{params['commit']}/{PATH.format(release)}"
        if version["source_url"] != expected_url:
            raise ValueError("GPR workbook is not pinned to its author archive commit")
        matching = [event for event in events if _matched_event(event, version, now)]
        if len(matching) != 1:
            raise ValueError(f"GPR release {release}: no unique public event; cannot verify historical availability")
        workbook = download(expected_url, 5 * 1024 * 1024)
        digest = hashlib.sha256(workbook).hexdigest()
        if digest != params["sha256"]:
            raise ValueError(f"GPR release {release}: pinned workbook digest changed")
        points = parse_workbook(workbook, datetime.strptime(release, "%Y%m%d").date())
        observed = [[day.isoformat(), value, version["published_at"], None] for day, value in points]
        if observed != version["observations"]:
            raise ValueError(f"GPR release {release}: archived rows differ from source")
        workbook_name = Path(PATH.format(release)).name
        workbooks.append((workbook_name, workbook))
        releases.append({"release": release, "commit": params["commit"], "event": matching[0],
                         "source_url": expected_url, "workbook_file": workbook_name,
                         "workbook_sha256": digest, "rows": len(observed),
                         "first_day": observed[0][0], "last_day": observed[-1][0],
                         "available_at": version["published_at"]})
    # All validation finishes before mkdir; manifest.json is written last. If an I/O
    # error leaves an incomplete directory, it is not evidence until the manifest exists.
    output_dir.mkdir(parents=True, exist_ok=False)
    for name, workbook in workbooks:
        (output_dir / name).write_bytes(workbook)
    requests = []
    for page, (url, raw) in enumerate(fetched, 1):
        name = f"github-events-page-{page}.json"
        (output_dir / name).write_bytes(raw)
        requests.append({"url": url, "file": name, "sha256": hashlib.sha256(raw).hexdigest()})
    manifest = {"schema_version": 1, "retrieved_at": now.isoformat(),
                "archive_sha256": hashlib.sha256(archive_bytes).hexdigest(),
                "event_responses": requests, "releases": releases,
                "status": "source_checked_not_human_approved"}
    (output_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                              encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New directory; must not exist")
    args = parser.parse_args()
    manifest = capture(args.archive, args.output)
    print(json.dumps({"output": str(args.output), "status": manifest["status"],
                      "releases": [v["release"] for v in manifest["releases"]]}))


if __name__ == "__main__":
    main()
