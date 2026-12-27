from dataclasses import replace
from datetime import date

import pytest
from dataset_requirements import (
    SHIPPED,
    audit_route,
    hormuz_inputs,
    resolve,
    route_inputs,
)


def _archive(*, published="2026-11-09", frequency="monthly"):
    return {"series": {SHIPPED.series_id: [{"published_at": published, "frequency": frequency,
             "unit": "mb/d", "params": {}, "source_url": SHIPPED.methodology_url,
             "observations": [["2026-10-01", 20, published, None]]}]}}


def test_quarterly_transit_never_fills_insurance_or_monthly_baseline():
    for i, req in enumerate(hormuz_inputs(date(2026, 10, 1), date(2026, 11, 27))):
        output = resolve(_archive(frequency="quarterly"), req)
        row, = output["candidates"]
        assert row["status"] == "incompatible"
        assert "frequency" in row["mismatched_fields"]
        assert ("denominator" in row["mismatched_fields"]) == (i > 0)
        assert "value" not in row and not output["ready_to_execute"]


def test_eligible_metadata_still_requires_availability_exact_period_and_verification():
    req, *_ = hormuz_inputs(date(2026, 10, 1), date(2026, 11, 27))
    source = replace(SHIPPED, shape=req.shape)
    results = [resolve(archive, query, candidates=(source,)) for archive, query in (
        (_archive(), req), (_archive(published="2026-12-01"), req),
        (_archive(frequency="quarterly"), req), (_archive(), replace(req, last_period=date(2026, 11, 1))),
    )]
    assert [r["candidates"][0]["status"] for r in results] == [
        "candidate_for_independent_verification", "no_data_as_of", "archive_metadata_mismatch", "missing_periods",
    ]
    assert all(not r["ready_to_execute"] for r in results)


@pytest.mark.parametrize("scenario,geo,denominator", [
    (10, "bosporus_strait", "baseline_tanker_volume"),
    (14, "panama_canal", "diverted_voyages_eligible_to_return"),
])
def test_other_routes_never_accept_hormuz_and_preserve_distinct_denominators(scenario, geo, denominator):
    first, last, cutoff = date(2026, 8, 1), date(2026, 10, 1), date(2026, 11, 27)
    requirements = route_inputs(scenario, first, last, cutoff)
    assert all(req.shape.geography == geo for req in requirements)
    assert requirements[-1].shape.denominator == denominator
    assert all(req.shape.population != "containers" for req in requirements)
    audit = audit_route(_archive(), scenario, first, last, cutoff)
    assert all(check["candidates"] == [] for check in audit["checks"])
    assert not audit["ready_to_execute"]


def test_panama_oil_context_does_not_count_as_transit_or_contract_evidence(monkeypatch):
    def source(raw, digest):
        assert (raw, digest) == (b"fixture", "digest")
        return {"source_url": "eia", "raw_sha256": "digest", "observations": [
            {"scenario": 10, "value": 3.3, "unit": "mb/d", "eligible_as_scenario_input": False},
            {"scenario": 14, "value": 2.3, "unit": "mb/d", "eligible_as_scenario_input": False},
        ]}

    monkeypatch.setattr("dataset_requirements.extract", source)
    first, last, cutoff = date(2026, 8, 1), date(2026, 10, 1), date(2026, 11, 27)
    audit = audit_route(_archive(), 14, first, last, cutoff, contextual_eia=(b"fixture", "digest"))
    context, = audit["context"]
    assert context["value"] == 2.3 and not context["eligible_as_scenario_input"]
    assert all(check["status"] == "no_compatible_candidate" for check in audit["checks"])
    assert not audit["ready_to_execute"]
