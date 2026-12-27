import gzip
import hashlib
import json
from datetime import UTC, date, datetime
from unittest.mock import patch

import pytest
from gpr_data import OWNER, PATH, SERIES_ID
from gpr_gharchive import import_hour
from history import HISTORY_START, _write_history, read_series
from snapshots import NoDataAsOf

SHA = "a" * 40
PARENT = "b" * 40
RELEASE = "20220224"
HOUR = datetime(2022, 3, 1, 14, tzinfo=UTC)
EVENT = {"id": "123", "type": "PushEvent", "public": True, "repo": {"name": OWNER},
         "created_at": "2022-03-01T14:46:05Z",
         "payload": {"head": SHA, "before": PARENT, "ref": "refs/heads/master"}}
WORKBOOK = b"workbook fixture"


def _fetch(event):
    line = json.dumps(event).encode() + b"\n"
    shard = gzip.compress(line)

    def fetch(hour, file):
        assert hour == HOUR
        file.write(shard)
        file.seek(0)
        return {"url": "https://data.gharchive.org/2022-03-01-14.json.gz",
                "sha256": hashlib.sha256(shard).hexdigest(), "bytes": len(shard)}

    return fetch, line


def _commit():
    return {"sha": SHA, "parents": [{"sha": PARENT}],
            "commit": {"committer": {"date": "2022-02-25T01:02:03Z"}},
            "files": [{"filename": PATH.format(RELEASE), "status": "added",
                       "sha": hashlib.sha1(f"blob {len(WORKBOOK)}\0".encode() + WORKBOOK,
                                           usedforsecurity=False).hexdigest()}]}


@pytest.mark.parametrize("status", ["added", "modified"])
def test_exact_shard_push_and_workbook_proof_gate_availability(tmp_path, status):
    path, evidence = tmp_path / "history.json", tmp_path / "evidence"
    _write_history(path, date(2026, 12, 1), {"fred.brent_spot": []})
    fetch, line = _fetch(EVENT)
    commit = _commit()
    commit["files"][0]["status"] = status
    with (patch("gpr_gharchive._fetch_shard", side_effect=fetch),
          patch("gpr_gharchive.download", side_effect=[json.dumps(commit).encode(), WORKBOOK]),
          patch("gpr_gharchive.parse_workbook", return_value=[(date(2022, 2, 24), 63.5)])):
        result = import_hour(path, evidence, HOUR, {RELEASE: SHA})
    assert (evidence / f"{RELEASE}-event.jsonl").read_bytes() == line
    proof = result["releases"][0]["publication_evidence"]
    assert proof["capture"] == "gharchive"
    assert proof["file_status"] == status
    assert result["releases"][0]["available_at"] == "2022-03-02"
    archive = json.loads(path.read_bytes())
    with pytest.raises(NoDataAsOf):
        read_series(archive, SERIES_ID, HISTORY_START, date(2022, 3, 1), date(2022, 3, 1))
    visible = read_series(archive, SERIES_ID, HISTORY_START, date(2022, 3, 2), date(2022, 3, 2))
    assert visible["observations"] == [{"date": "2022-02-24", "available_at": "2022-03-02", "value": 63.5}]


@pytest.mark.parametrize("event,match", [
    ({**EVENT, "public": False}, "no matching public"),
    ({**EVENT, "created_at": "2022-02-28T14:46:05Z"}, "requested historical hour"),
    ({**EVENT, "payload": {**EVENT["payload"], "head": "c" * 40}}, "no matching public"),
])
def test_invalid_evidence_never_fetches_workbook_or_changes_archive(tmp_path, event, match):
    path, evidence = tmp_path / "history.json", tmp_path / "evidence"
    _write_history(path, date(2026, 12, 1), {"fred.brent_spot": []})
    before = path.read_bytes()
    fetch, _ = _fetch(event)
    with (patch("gpr_gharchive._fetch_shard", side_effect=fetch),
          patch("gpr_gharchive.download") as download, pytest.raises(ValueError, match=match)):
        import_hour(path, evidence, HOUR, {RELEASE: SHA})
    download.assert_not_called()
    assert path.read_bytes() == before and not evidence.exists()


@pytest.mark.parametrize("kind,match", [
    ("parent", "first parent"), ("path", "exact GPR workbook"), ("bytes", "published Git blob"),
])
def test_import_rejects_mismatched_commit_or_workbook(tmp_path, kind, match):
    evidence = tmp_path / "evidence"
    fetch, _ = _fetch(EVENT)
    commit = _commit()
    if kind == "parent":
        commit["parents"][0]["sha"] = "d" * 40
    elif kind == "path":
        commit["files"][0]["status"] = "removed"
    with (patch("gpr_gharchive._fetch_shard", side_effect=fetch),
          patch("gpr_gharchive.download", side_effect=[json.dumps(commit).encode(), WORKBOOK + b"changed"]),
          pytest.raises(ValueError, match=match)):
        import_hour(None, evidence, HOUR, {RELEASE: SHA})
    assert not evidence.exists()


def test_expected_shard_digest_mismatch_aborts_before_event_parsing(tmp_path):
    fetch, _ = _fetch(EVENT)
    with (patch("gpr_gharchive._fetch_shard", side_effect=fetch),
          patch("gpr_gharchive._events") as events, pytest.raises(ValueError, match="shard SHA-256")):
        import_hour(None, tmp_path / "evidence", HOUR, {RELEASE: SHA}, expected_shard_sha256="0" * 64)
    events.assert_not_called()
