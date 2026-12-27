import hashlib
import json
from dataclasses import replace
from datetime import UTC, date, datetime
from threading import Event
from time import monotonic, sleep

import pytest
from api import get_reference_data
from web_discovery import (
    DATASET,
    EDITIONS,
    ReferenceRecovery,
    ReferenceUnavailable,
    discover_and_publish,
    import_historical,
    read_reference,
    searxng_config,
)

BASE = "https://search.example.org"
SEARCH = BASE + "/search"


@pytest.fixture
def sources(monkeypatch):
    pdfs = {edition.url: f"%PDF- fixture {edition.date}".encode() for edition in EDITIONS}
    editions = tuple(replace(edition, sha256=hashlib.sha256(pdfs[edition.url]).hexdigest()) for edition in EDITIONS)
    monkeypatch.setattr("web_discovery.EDITIONS", editions)
    queries = {edition.query: edition.url for edition in editions}
    return pdfs, queries


def test_search_publish_cutoff_and_idempotence(tmp_path, monkeypatch, sources):
    pdfs, queries = sources
    calls = []

    def download(url, *, params=None, headers=None):
        calls.append(url)
        if url == SEARCH:
            assert params["format"] == "json" and "key" not in params
            assert headers == {"X-API-Key": "key"}
            return json.dumps({"results": [{"url": "https://example.org/fake.pdf", "content": "999"},
                                           {"url": queries[params["q"]].removesuffix(".pdf") + ".PDF#page=1"}]}).encode()
        assert headers is None and params is None
        return pdfs[url]

    path = tmp_path / "references.sqlite3"
    t0 = datetime(2026, 12, 4, tzinfo=UTC)
    result = discover_and_publish(path, BASE, "key", download=download, clock=lambda: t0)
    assert calls == [SEARCH, EDITIONS[0].url, EDITIONS[1].url]
    assert [row["value"] for row in result["observations"]] == [359, 424]
    assert result["status"] == "conflicting_published_estimates"
    with pytest.raises(ValueError, match="cutoff"):
        read_reference(path, date(2026, 12, 4))
    later = discover_and_publish(path, BASE, "key", download=download,
                                 clock=lambda: datetime(2026, 12, 6, tzinfo=UTC))
    assert later["observations"] == result["observations"]
    monkeypatch.setenv("MARKET_REFERENCE_ARCHIVE", str(path))
    assert get_reference_data(DATASET, "2026-12-05") == result
    assert get_reference_data(DATASET, "2026-11-27")["error"]["code"] == "reference_unavailable"


@pytest.mark.parametrize("failure", ["search", "digest"])
def test_no_partial_publication_or_untrusted_fetch(tmp_path, sources, failure):
    pdfs, queries = sources

    def download(url, *, params=None, headers=None):
        if url == SEARCH:
            assert headers == {"Authorization": "Bearer key"}
            hit = queries[params["q"]]
            if failure == "search":
                hit = "https://www.eia.gov.example.org/other.pdf"
            return json.dumps({"results": [{"url": hit}]}).encode()
        assert headers is None
        raw = pdfs[url]  # Any non-primary fetch fails the test.
        return raw + b" changed" if failure == "digest" and url == EDITIONS[1].url else raw

    path = tmp_path / "references.sqlite3"
    with pytest.raises(ValueError, match="reviewed"):
        discover_and_publish(path, BASE, "key", auth="bearer", download=download)
    assert not path.exists()


def test_lookup_queues_once_then_obeys_cutoff(tmp_path, sources):
    pdfs, queries = sources
    started, release = Event(), Event()
    calls = []

    def download(url, *, params=None, headers=None):
        if url == SEARCH:
            return json.dumps({"results": [{"url": queries[params["q"]]}]}).encode()
        return pdfs[url]

    def publish(path, url, key, *, auth):
        calls.append(url)
        started.set()
        if not release.wait(5):
            raise ValueError("test publisher timed out")
        return discover_and_publish(path, url, key, auth=auth, download=download,
                                    clock=lambda: datetime(2026, 12, 4, tzinfo=UTC))

    recovery = ReferenceRecovery(tmp_path / "reference.sqlite3", BASE, "key", "bearer", publish=publish)
    early, eligible = date(2026, 12, 4), date(2026, 12, 5)
    assert recovery.lookup(early) == ("pending", None)
    assert started.wait(5)
    try:
        assert recovery.lookup(eligible) == ("pending", None)
        assert calls == [BASE]
    finally:
        release.set()
    deadline = monotonic() + 5
    while recovery.lookup(eligible)[0] == "pending" and monotonic() < deadline:
        sleep(0.01)
    state, data = recovery.lookup(eligible)
    assert state == "available" and [row["value"] for row in data["observations"]] == [359, 424]
    assert recovery.lookup(early) == ("after_cutoff", None)


def test_historical_capture_checks_digest_and_cutoff(tmp_path, monkeypatch, sources):
    pdfs, _ = sources
    import web_discovery

    current, old = web_discovery.EDITIONS
    monkeypatch.setattr(web_discovery, "HISTORICAL_CAPTURES", {
        current.sha256: ("20250707112646", "algeria.PDF"), old.sha256: ("20240529190429", "algeria.pdf"),
    })
    path = tmp_path / "history.sqlite3"
    with pytest.raises(ValueError, match="reviewed edition"):
        import_historical(path, download=lambda _: pdfs[current.url])
    assert not path.exists()
    result = import_historical(path, download=lambda url: pdfs[current.url if url.endswith(".PDF") else old.url])
    assert result["as_of"] == "2025-07-08"
    assert all(row["availability_evidence_url"].startswith("https://web.archive.org/") for row in result["observations"])
    with pytest.raises(ReferenceUnavailable):
        read_reference(path, date(2025, 7, 7))
    assert read_reference(path, date(2026, 11, 27))["observations"] == result["observations"]


def test_search_config_rejects_embedded_keys_and_unsafe_headers():
    with pytest.raises(ValueError, match="base URL"):
        searxng_config(BASE + "?secret=invalid", "test", "x-api-key")
    with pytest.raises(ValueError, match="key format"):
        searxng_config(BASE, "bad\r\nkey", "bearer")
    with pytest.raises(ValueError, match="SEARXNG_AUTH"):
        searxng_config(BASE, "test", "cookie")
