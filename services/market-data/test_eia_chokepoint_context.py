import hashlib

import pytest
from eia_chokepoint_context import capture_candidate, extract, verify_candidate


def _table(number, label, period, value):
    return (f"<table><caption>Table {number}. Fixture</caption><tr><td>million barrels per day</td></tr>"
            f"<tr><th>&nbsp;</th><th>{period}</th><th>2024</th></tr>"
            f"<tr><td><strong>{label}</strong></td><td>{value}</td><td>1</td></tr></table>")


def _body():
    return (_table(3, "Total oil flows through the Strait of Hormuz", "1H25", 20.9)
            + _table(6, "Total oil flows through the Bosporus Strait", "1H25", 3.3)
            + _table(7, "Panama Canal total oil", "FY 2025", 2.3)).encode()


def test_exact_route_and_period_are_context_only():
    raw = _body()
    result = extract(raw, hashlib.sha256(raw).hexdigest())
    assert not result["historical_availability_verified"]
    assert [(item["scenario"], item["value"]) for item in result["observations"]] == [(6, 20.9), (10, 3.3), (14, 2.3)]
    assert all(not item["eligible_as_scenario_input"] for item in result["observations"])


@pytest.mark.parametrize("before,after", [(b"million barrels per day", b"ship count"),
                                         (b"FY 2025", b"2025"), (b"Table 6.", b"Table 5."),
                                         (b"Bosporus Strait", b"Dardanelles Strait")])
def test_wrong_units_calendar_table_or_route_are_rejected(before, after):
    raw = _body().replace(before, after)
    with pytest.raises(ValueError):
        extract(raw, hashlib.sha256(raw).hexdigest())


def test_independent_refetch_never_publishes_to_market_data(tmp_path, monkeypatch):
    responses = iter([_body(), _body()])
    monkeypatch.setattr("eia_chokepoint_context.download_primary", lambda: next(responses))
    candidate_dir = tmp_path / "candidate"
    candidate = capture_candidate(candidate_dir)
    assert candidate["status"] == "unverified_context_candidate"
    result = verify_candidate(candidate_dir)
    assert result["fresh_sha256"] == candidate["extracted"]["raw_sha256"]
    assert not result["admitted_to_market_data"] and not result["historical_availability_verified"]
    assert {p.name for p in candidate_dir.iterdir()} == {"source.html", "candidate.json", "verification.json"}


def test_source_revision_gets_no_receipt(tmp_path, monkeypatch):
    responses = iter([_body(), _body().replace(b"20.9", b"20.8")])
    monkeypatch.setattr("eia_chokepoint_context.download_primary", lambda: next(responses))
    candidate_dir = tmp_path / "candidate"
    capture_candidate(candidate_dir)
    with pytest.raises(ValueError, match="source changed"):
        verify_candidate(candidate_dir)
    assert not (candidate_dir / "verification.json").exists()


def test_unpinned_revision_is_rejected():
    with pytest.raises(ValueError, match="pinned bytes"):
        extract(_body(), "a" * 64)
