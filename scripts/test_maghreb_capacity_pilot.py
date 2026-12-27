import hashlib
from datetime import date

import pytest
from maghreb_capacity_pilot import evaluate
from probe_geopolitical_scenarios import SCENARIOS, parse_scenarios


def test_original_case_uses_half_of_technical_capacity_for_half_a_year(monkeypatch):
    pdf, old = b"%PDF-test", b"%PDF-old"
    monkeypatch.setattr("maghreb_capacity_pilot.CAPACITY_SHA256", hashlib.sha256(pdf).hexdigest())
    monkeypatch.setattr("maghreb_capacity_pilot.OLDER_SHA256", hashlib.sha256(old).hexdigest())
    text = dict(parse_scenarios(SCENARIOS.read_text(encoding="utf-8")))[11]
    result = evaluate(text, pdf, old, date(2026, 11, 27))
    assert result["original_text"] == text
    latest, older = result["alternatives"]
    assert latest["conditional_volume_bcf"] == "89.75" and latest["conditional_volume_bcm_rounded"] == "2.54"
    assert older["conditional_volume_bcf"] == "106.0" and older["conditional_volume_bcm_rounded"] == "3.00"
    assert all(not version["source"]["historical_availability_verified"] for version in result["alternatives"])
    assert result["capacity_conflict"] == "unresolved_between_eia_editions"
    assert not result["live_report"] and not result["portfolio_effect_modelled"]
    with pytest.raises(ValueError, match="requires the unchanged scenario"):
        evaluate(text.replace("на половине", "на полной"), pdf, old, date(2026, 11, 27))
    with pytest.raises(ValueError, match="pinned"):
        evaluate(text, pdf + b"change", old, date(2026, 11, 27))
    with pytest.raises(ValueError, match="pinned"):
        evaluate(text, pdf, pdf, date(2026, 11, 27))
    with pytest.raises(ValueError, match="dated later"):
        evaluate(text, pdf, old, date(2025, 6, 4))
