"""Conditional scenario 11 capacity; never a prediction of delivered gas."""

import argparse
import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from probe_geopolitical_scenarios import SCENARIOS, parse_scenarios

SOURCE = "https://www.eia.gov/international/content/analysis/countries_long/Algeria/algeria.pdf"
CAPACITY_SHA256 = "082f958c0da1aeb4396e7730357751e625d725e63a75173cc39588ed0109462a"
SOURCE_DATE = date(2025, 6, 5)
OLDER_SOURCE = "https://www.eia.gov/international/content/analysis/countries_long/algeria/archive/pdf/algeria_2023.pdf"
OLDER_SHA256 = "e44b313e6202c9d82088124e9b5f8ee6627b24a6cc203ddde6ace48b929b63d1"
OLDER_DATE = date(2023, 3, 2)
HYPOTHESIS = ("Алжир и Марокко восстанавливают дипломатические отношения. "
              "Газопровод через Марокко снова запускают, но первые полгода он работает на половине мощности.")


def evaluate(text, reference, older_reference, cutoff):
    if " ".join(text.split()) != HYPOTHESIS:
        raise ValueError("requires the unchanged scenario 11 with half capacity for the first six months")
    for raw, pin in ((reference, CAPACITY_SHA256), (older_reference, OLDER_SHA256)):
        if not raw.startswith(b"%PDF-") or hashlib.sha256(raw).hexdigest() != pin:
            raise ValueError("capacity extracts are pinned to both exact EIA PDFs")
    if cutoff < SOURCE_DATE:
        raise ValueError("the EIA brief is dated later than the requested cutoff")
    def case(rating, source, stamp, table, pin):
        volume = Decimal(rating) * Decimal("0.5") * Decimal(6) / 12
        return {"annual_reference_capacity_bcf": str(rating), "conditional_volume_bcf": str(volume),
                "conditional_volume_bcm_rounded": str(round(volume * Decimal("0.028316846592"), 2)),
                "source": {"url": source, "printed_date": stamp.isoformat(), "table": table,
                           "sha256": pin, "historical_availability_verified": False}}
    return {"result_type": "conditional_capacity_envelope", "original_text": text,
            "selection_sha256": hashlib.sha256(text.encode()).hexdigest(), "cutoff": cutoff.isoformat(),
            "route": "Algeria to Spain/Portugal via Morocco", "horizon_months": 6,
            "assumed_utilization_share": "0.5", "capacity_conflict": "unresolved_between_eia_editions",
            "alternatives": [case(359, SOURCE, SOURCE_DATE, 4, CAPACITY_SHA256),
                             case(424, OLDER_SOURCE, OLDER_DATE, 6, OLDER_SHA256)],
            "time_convention": "six months treated as six twelfths of the annual rating",
            "limitations": ["Technical reference capacity, not actual deliveries or a contract.",
                            "No validation of reverse flow, restart date, compression limits or market impact.",
                            "Document label is not independent proof of point-in-time byte availability."],
            "portfolio_effect_modelled": False, "live_report": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", required=True, type=Path)
    parser.add_argument("--older-reference", required=True, type=Path, help="Pinned EIA 2023 edition")
    parser.add_argument("--as-of", required=True, type=date.fromisoformat)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    refs = []
    for path in (args.reference, args.older_reference):
        with path.open("rb") as file:
            raw = file.read(2_000_001)
        if len(raw) > 2_000_000:
            parser.error("capacity reference exceeds the expected file size")
        refs.append(raw)
    text = dict(parse_scenarios(SCENARIOS.read_text(encoding="utf-8")))[11]
    result = evaluate(text, *refs, args.as_of)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
