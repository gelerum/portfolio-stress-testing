import json
from pathlib import Path

import pytest
from iss_coverage_check import candles, compare, query
from iss_replay_sensitivity import sensitivity


def page(*rows):
    return {"candles": {"columns": ["begin", "close", "volume"], "data": list(rows)}}


def test_pagination_requires_empty_page_and_preserves_weekend():
    pages = {
        "u0": page(["2025-03-01 00:00:00", 120, 10]),
        "u1": page(["2025-03-02 00:00:00", None, 0]),
        "u2": page(),
    }
    assert candles(pages.__getitem__, "u") == ({"2025-03-01": 120}, [1, 1, 0])


@pytest.mark.parametrize(
    "bad", [{"error": "access denied"}, page(), page(["2025-03-01", 120])]
)
def test_rejects_unavailable_or_malformed_data(bad):
    with pytest.raises((ValueError, KeyError)):
        candles(lambda _: bad, "u")


def test_board_transition_and_missing_candle():
    rows = {
        query("LKOH", "TQBR") + "0": page(["2025-03-01", 100, 1]),
        query("SBMM", "TQTF") + "0": page(["2026-06-19", 20, 1]),
        query("SBMM", "TQBR") + "0": page(["2026-06-22", 21, 1]),
    }
    archive = json.dumps(
        {
            "series": {
                f"moex.close.{t}": [{"published_at": None, "observations": marks}]
                for t, marks in {
                    "LKOH": [["2025-03-01", 100]],
                    "SBMM": [["2026-06-19", 20]],
                }.items()
            }
        }
    ).encode()
    result = compare(archive, lambda url: rows.get(url, page()))
    assert result["results"]["SBMM"]["only_iss"] == ["2026-06-22"]
    rows[query("SBMM", "TQBR") + "0"] = page(["2026-06-19", 21, 1])
    with pytest.raises(ValueError, match="Overlapping boards"):
        compare(archive, lambda url: rows.get(url, page()))


def test_sensitivity_refuses_wrong_archive(tmp_path):
    archive = tmp_path / "archive.json"
    archive.write_text("{}")
    report = (
        Path(__file__).resolve().parents[1]
        / "docs/research/artifacts/experiment-plan/iss-coverage.json"
    )
    with pytest.raises(ValueError, match="different archive"):
        sensitivity(archive, json.loads(report.read_bytes()))
