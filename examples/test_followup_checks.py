import json
from pathlib import Path

from archive_coverage_check import coverage
from template_selection_control import baseline, score

ARTIFACTS = (
    Path(__file__).resolve().parents[1] / "docs/research/artifacts/experiment-plan"
)


def test_score_reproduces_recorded_run():
    report = json.loads((ARTIFACTS / "routing-followup.json").read_bytes())
    routes = [row for batch in report["batches"] for row in batch["routes"]]
    result = score(routes)
    assert result == {
        k: v for k, v in report.items() if k not in ("complete", "scope", "batches")
    }
    assert result["lift_pp"] == -30
    assert not result["gate"]
    assert score([*routes, routes[0]])["anomalies"] == 1
    assert score([*routes, {"portfolio": 1}])["anomalies"] == 1


def test_baseline_requires_portfolio_and_source():
    request = "Brent up 15% for 5 trading sessions"
    assert baseline("oil", request, "brief:oil") == "brent"
    assert baseline("bonds", request, "brief:oil") == "unsupported"
    assert baseline("oil", request, None) == "unsupported"


def test_observed_date_is_not_classified_as_closed():
    def edition(dates):
        return [{"published_at": None, "observations": [[d, 1] for d in dates]}]

    report = coverage(
        {
            "series": {
                "moex.close.LKOH": edition(["2025-03-01", "2025-03-02", "2025-03-03"]),
                "moex.close.SBMM": edition(["2025-03-01", "2025-03-03"]),
            }
        }
    )
    row = report["windows"][3]
    assert row["common"] == 2
    assert row["common_weekend"] == ["2025-03-01"]
    assert row["only_lkoh_weekend"] == ["2025-03-02"]
    assert row["only_sbmm"] == []
