import hashlib
import json
from datetime import UTC, date, datetime
from unittest.mock import patch

import pytest
from gpr_evidence import capture
from history import _write_history

RELEASE = "20261123"
SHA = "a" * 40
WORKBOOK = bytes.fromhex("d0cf11e0a1b11ae1")
EVENT = {"id": "123", "type": "PushEvent", "public": True, "repo": {"name": "iacoviel/iacoviel.github.io"},
         "created_at": "2026-11-23T15:05:13Z", "payload": {"head": SHA, "ref": "refs/heads/master"}}
URL = (f"https://raw.githubusercontent.com/iacoviel/iacoviel.github.io/{SHA}/"
       f"gpr_archive_files/data_gpr_daily_recent_{RELEASE}.xls")


def _archive(path):
    _write_history(path, date(2026, 12, 1), {"fred.brent_spot": [], "gpr.global.daily": [{
        "provider": "gpr_author_archive", "unit": "index", "frequency": "daily", "source_url": URL,
        "published_at": "2026-11-24", "params": {"release": RELEASE, "commit": SHA,
            "sha256": hashlib.sha256(WORKBOOK).hexdigest(), "publication_evidence": {
                "kind": "github_public_master_push", "event_id": "123",
                "created_at": "2026-11-23T15:05:13+00:00"}},
        "observations": [["2026-11-23", 135.5, "2026-11-24", None]],
    }]})


def test_capture_keeps_original_event_response_and_reconciles_source(tmp_path):
    archive, out = tmp_path / "history.json", tmp_path / "evidence"
    _archive(archive)
    event_response = json.dumps([EVENT], separators=(",", ":")).encode()
    with (patch("gpr_evidence.download", side_effect=[event_response, WORKBOOK]) as fetch,
          patch("gpr_evidence.parse_workbook", return_value=[(date(2026, 11, 23), 135.5)]),
          patch("gpr_evidence.utc_now", return_value=datetime(2026, 12, 4, tzinfo=UTC))):
        manifest = capture(archive, out)
    assert manifest["status"] == "source_checked_not_human_approved"
    assert (out / "github-events-page-1.json").read_bytes() == event_response
    assert manifest["event_responses"][0]["sha256"] == hashlib.sha256(event_response).hexdigest()
    entry = manifest["releases"][0]
    assert entry["event"] == EVENT
    assert (out / entry["workbook_file"]).read_bytes() == WORKBOOK
    assert fetch.call_args_list[1].args[0] == URL
    assert json.loads((out / "manifest.json").read_text()) == manifest


@pytest.mark.parametrize("event, source", [
    ({**EVENT, "public": False}, WORKBOOK),
    ({**EVENT, "payload": {"head": "b" * 40, "ref": "refs/heads/master"}}, WORKBOOK),
    (EVENT, WORKBOOK + b"changed"),
])
def test_capture_rejects_mismatched_event_or_bytes_without_bundle(tmp_path, event, source):
    archive, out = tmp_path / "history.json", tmp_path / "evidence"
    _archive(archive)
    with (patch("gpr_evidence.download", side_effect=[json.dumps([event]).encode(), source]),
          patch("gpr_evidence.parse_workbook", return_value=[(date(2026, 11, 23), 135.5)]),
          patch("gpr_evidence.utc_now", return_value=datetime(2026, 12, 4, tzinfo=UTC)),
          pytest.raises(ValueError)):
        capture(archive, out)
    assert not out.exists()
