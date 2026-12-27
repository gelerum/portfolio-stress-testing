from datetime import date, timedelta

import pytest
from geopolitical_factor_pilot import run, study_readiness
from probe_geopolitical_scenarios import SCENARIOS, parse_scenarios

CUTOFF = date(2026, 11, 24)
ID = "gpr.global.daily"


def _version(release_day, level):
    published = (release_day + timedelta(days=1)).isoformat()
    return {"published_at": published, "provider": "gpr_author_archive", "unit": "index", "frequency": "daily",
            "params": {"publication_evidence": {"kind": "github_public_master_push"}, "column": "GPRD",
                       "sha256": "a" * 64, "release": release_day.strftime("%Y%m%d")},
            "source_url": "https://example.test/fixture.xls",
            "observations": [[(release_day - timedelta(days=i)).isoformat(), level + i % 15, published, None]
                             for i in reversed(range(180))]}


def _archive():
    return {"schema_version": 1, "start": "2022-01-01", "through": "2026-12-01", "series": {
        ID: [_version(date(2026, 11, 23), 200), _version(date(2026, 11, 16), 100)],
    }}


def test_all_15_texts_remain_unchanged_and_benchmark_never_becomes_event_estimate():
    scenarios = parse_scenarios(SCENARIOS.read_text(encoding="utf-8"))
    output = run(_archive(), scenarios, CUTOFF, 7, archive_sha256="f" * 64)
    assert output["factor_sensitivities"] == 15
    assert output["portfolio_estimates"] == output["event_estimates"] == 0
    assert [(row["number"], row["description"]) for row in output["runs"]] == scenarios
    benchmarks = [row["sensitivity"] for row in output["runs"]]
    assert all(benchmarks[0]["points"] == value["points"] for value in benchmarks)
    assert all(row["event_to_factor"] == "planning_gap" and row["portfolio_positions_evaluated"] == 0
               for row in output["runs"])
    assert "пролив открыт" in benchmarks[5]["original_text"]
    assert "ни одного перевода" in benchmarks[14]["original_text"]
    assert output["study"]["verified_release_dates"] == 2
    assert output["study"]["advancing_observation_release_dates"] == 2
    assert output["study"]["state"] == "insufficient_pit_vintages"


def test_no_revisions_leak_and_prepublication_report_is_blocked():
    archive = _archive()
    rows = [(6, "Ормуз открыт; численная амплитуда неизвестна.")]
    before = run(archive, rows, date(2026, 11, 16), 7, archive_sha256="f" * 64)
    assert before["runs"][0]["state"] == "blocked"
    assert before["study"]["verified_release_dates"] == before["factor_sensitivities"] == 0
    for day, expected in ((date(2026, 11, 23), 100), (CUTOFF, 200)):
        report = run(archive, rows, day, 7, archive_sha256="f" * 64)
        assert report["runs"][0]["sensitivity"]["baseline_index"] == expected


def test_republished_window_does_not_count_as_new_observation_signal():
    archive = _archive()
    archive["series"][ID][0]["observations"] = [
        [date_value, value + 1, "2026-11-24", None]
        for date_value, value, _, _ in archive["series"][ID][1]["observations"]
    ]
    state = study_readiness(archive, CUTOFF)
    assert state["verified_release_dates"] == 2
    assert state["advancing_observation_release_dates"] == 1
    assert state["portfolio_model_admitted"] is False


def test_retrieval_date_alone_does_not_count_as_historical_publication_evidence():
    archive = _archive()
    archive["series"][ID][0]["params"]["publication_evidence"] = {"kind": "first_retrieval"}
    assert study_readiness(archive, CUTOFF)["verified_release_dates"] == 1
    with pytest.raises(ValueError, match="cutoff"):
        run(archive, [], date(2026, 12, 2), 7, archive_sha256="f" * 64)
