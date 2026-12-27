import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest
from api import check_coverage, get_market_data
from gpr_data import (
    SERIES_ID,
    NoRedirect,
    import_releases,
    load_release,
    parse_workbook,
)
from history import (
    HISTORY_START,
    _write_history,
    archive_write_lock,
    open_history,
    read_series,
)
from snapshots import NoDataAsOf


class Sheet:
    ncols = 11

    def __init__(self, rows):
        self.rows = rows
        self.nrows = len(rows)

    def row_values(self, index):
        return self.rows[index]

    def cell_value(self, row, column):
        return self.rows[row][column]


class Workbook:
    nsheets = 1

    def __init__(self, rows):
        self.sheet = Sheet(rows)

    def sheet_by_index(self, index):
        assert index == 0
        return self.sheet


HEADER = ["DAY", "N10D", "GPRD", "GPRD_ACT", "GPRD_THREAT"] + [""] * 6
OLE = bytes.fromhex("d0cf11e0a1b11ae1")


def test_workbook_validates_columns_dates_and_values():
    with patch("gpr_data.xlrd.open_workbook", return_value=Workbook([
        HEADER, ["20261121", 200.0, 100.0] + [""] * 8,
        ["20261123", 200.0, 135.5] + [""] * 8,
    ])):
        assert parse_workbook(OLE, date(2026, 11, 23))[-1] == (date(2026, 11, 23), 135.5)
    for rows in ([HEADER, ["20261124", 200.0, 135.5] + [""] * 8],
                 [HEADER, ["20261123", 200.0, float("nan")] + [""] * 8],
                 [HEADER, ["20261123", 200.0, 135.5] + [""] * 8,
                  ["20261123", 200.0, 135.5] + [""] * 8],
                 [["WRONG"] * 11, ["20261123", 200.0, 135.5] + [""] * 8]):
        with patch("gpr_data.xlrd.open_workbook", return_value=Workbook(rows)), pytest.raises(ValueError):
            parse_workbook(OLE, date(2026, 11, 23))
    with pytest.raises(ValueError, match="legacy Excel"):
        parse_workbook(b"not xls", date(2026, 11, 23))


def test_only_public_master_push_can_backdate_availability_not_commit_metadata():
    retrieved = datetime(2026, 12, 4, 12, tzinfo=UTC)
    # The committer can write an arbitrarily early timestamp, but the public push was Nov 25.
    commit = json.dumps([{"sha": "a" * 40, "commit": {"committer": {"date": "2026-11-16T00:00:00Z"}}}]).encode()
    event = {"id": "123", "type": "PushEvent", "public": True, "repo": {"name": "iacoviel/iacoviel.github.io"},
             "created_at": "2026-11-25T10:00:00Z", "payload": {"head": "a" * 40, "ref": "refs/heads/master"}}
    with (patch("gpr_data.download", side_effect=[commit, OLE, json.dumps([event]).encode()]) as fetch,
          patch("gpr_data.utc_now", return_value=retrieved),
          patch("gpr_data.parse_workbook", return_value=[(date(2026, 11, 23), 135.5)])):
        version = load_release("20261123")
    assert version["published_at"] == "2026-11-26"
    assert version["observations"] == [["2026-11-23", 135.5, "2026-11-26", None]]
    assert version["params"]["sha256"] == hashlib.sha256(OLE).hexdigest()
    assert version["params"]["publication_evidence"]["event_id"] == "123"
    assert "/" + "a" * 40 + "/gpr_archive_files/" in fetch.call_args_list[1].args[0]
    for wrong in ({**event, "public": False},
                  {**event, "payload": {"head": "b" * 40, "ref": "refs/heads/master"}},
                  {**event, "payload": {"head": "a" * 40, "ref": "refs/heads/other"}}):
        with (patch("gpr_data.download", side_effect=[commit, OLE, json.dumps([wrong]).encode()]),
              patch("gpr_data.utc_now", return_value=retrieved),
              patch("gpr_data.parse_workbook", return_value=[(date(2026, 11, 23), 135.5)])):
            version = load_release("20261123")
        assert version["published_at"] == "2026-12-05"
        assert version["params"]["publication_evidence"]["kind"] == "first_retrieval"


def test_redirect_handler_refuses_followup_request():
    assert NoRedirect().redirect_request(None, None, 302, "Found", {}, "http://unsafe.invalid/") is None


def _version(release, available, value):
    return {"provider": "gpr_author_archive", "unit": "index", "frequency": "daily",
            "source_url": f"https://raw.githubusercontent.com/author/{release}",
            "published_at": available, "params": {"release": release, "sha256": release,
                                                   "publication_evidence": {"kind": "github_public_master_push"}},
            "observations": [["2026-11-16", value, available, None]]}


def test_import_keeps_vintages_and_excludes_future_revisions(tmp_path: Path):
    path = tmp_path / "history.json"
    core = {"fred.brent_spot": [{"published_at": None, "observations": []}]}
    _write_history(path, date(2026, 11, 28), core)
    first = _version("20261116", "2026-11-17", 100.0)
    second = _version("20261123", "2026-11-24", 115.0)
    with patch("gpr_data.load_release", side_effect=[second, first]):
        import_releases(path, ["20261123", "20261116"])
    archive = json.loads(path.read_text())
    assert archive["series"]["fred.brent_spot"] == core["fred.brent_spot"]
    assert [v["params"]["release"] for v in archive["series"][SERIES_ID]] == ["20261123", "20261116"]
    with pytest.raises(NoDataAsOf):
        read_series(archive, SERIES_ID, HISTORY_START, date(2026, 11, 16), date(2026, 11, 16))
    assert read_series(archive, SERIES_ID, HISTORY_START, date(2026, 11, 23), date(2026, 11, 16))[
        "observations"][0]["value"] == 100.0
    assert read_series(archive, SERIES_ID, HISTORY_START, date(2026, 11, 25), date(2026, 11, 16))[
        "observations"][0]["value"] == 115.0
    with patch.dict("os.environ", {"MARKET_DATA_HISTORY_PATH": str(path)}):
        assert check_coverage([SERIES_ID], "2026-11-16", "2026-11-16")["series"][SERIES_ID] == {
            "status": "not_yet_published", "published_at": "2026-11-17"}
        assert get_market_data([SERIES_ID], "2026-11-16", "2026-11-23")["series"][SERIES_ID][
            "params"]["release"] == "20261116"
        assert get_market_data([SERIES_ID], "2026-11-16", "2026-11-24")["series"][SERIES_ID][
            "params"]["release"] == "20261123"
    original = path.read_bytes()
    with patch("gpr_data.load_release", return_value=second):
        import_releases(path, ["20261123"])
    assert path.read_bytes() == original
    # An expired GitHub event must not erase the earlier, documented push evidence.
    later = {**second, "published_at": "2026-12-05", "observations": [
        ["2026-11-16", 115.0, "2026-12-05", None]]}
    with patch("gpr_data.load_release", return_value=later):
        import_releases(path, ["20261123"])
    assert path.read_bytes() == original
    with patch("gpr_data.load_release", return_value={**second, "observations": []}), pytest.raises(
        ValueError, match="has changed"
    ):
        import_releases(path, ["20261123"])
    assert path.read_bytes() == original


def test_archive_lock_can_be_shared_by_reader_and_writer_owners(tmp_path):
    path = tmp_path / "history.json"
    lockfile = tmp_path / "history.json.lock"
    lockfile.write_bytes(b"")
    lockfile.chmod(0o444)
    with archive_write_lock(path):
        assert lockfile.exists()


def test_concurrent_imports_do_not_erase_each_other(tmp_path):
    path = tmp_path / "history.json"
    _write_history(path, date(2026, 11, 28), {"fred.brent_spot": []})
    barrier = Barrier(2)

    def load(release):
        barrier.wait(timeout=5)
        return _version(release, "2026-11-17" if release == "20261116" else "2026-11-24", 100.0)

    with patch("gpr_data.load_release", side_effect=load), ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(import_releases, path, [release]) for release in ("20261116", "20261123")]
        for future in futures:
            future.result(timeout=10)
    assert len(json.loads(path.read_text())["series"][SERIES_ID]) == 2


def test_legacy_commit_dated_archive_is_rejected(tmp_path):
    path = tmp_path / "history.json"
    old = _version("20261116", "2026-11-17", 100.0)
    old["params"].pop("publication_evidence")
    _write_history(path, date(2026, 11, 28), {"fred.brent_spot": [], SERIES_ID: [old]})
    with pytest.raises(NoDataAsOf):
        read_series(json.loads(path.read_text()), SERIES_ID, HISTORY_START, date(2026, 11, 23),
                    date(2026, 11, 16))
    with patch("gpr_data.load_release", return_value=_version("20261123", "2026-11-24", 115.0)), pytest.raises(
        ValueError, match="legacy GPR"
    ):
        import_releases(path, ["20261123"])


def test_pinned_archive_can_hold_more_than_four_megabytes(tmp_path):
    path = tmp_path / "history.json"
    _write_history(path, date(2026, 11, 28), {"fred.brent_spot": [], "gpr.global.daily": [
        {"published_at": "2026-11-17", "description": "x" * (4 * 1024 * 1024), "observations": []}]})
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with patch.dict("os.environ", {"MARKET_DATA_HISTORY_PATH": str(path), "MARKET_DATA_HISTORY_SHA256": digest}):
        assert SERIES_ID in open_history(date(2026, 11, 20))["series"]


def test_future_release_does_not_change_archive(tmp_path):
    path = tmp_path / "history.json"
    _write_history(path, date(2026, 11, 20), {"fred.brent_spot": []})
    original = path.read_bytes()
    with patch("gpr_data.load_release", return_value=_version("20261123", "2026-11-24", 115.0)), pytest.raises(
        ValueError, match="newer than"
    ):
        import_releases(path, ["20261123"])
    assert path.read_bytes() == original
