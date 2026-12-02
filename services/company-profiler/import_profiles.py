"""Import operator-sourced issuer profiles, or enrich them with ShareBy metadata."""

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from company_profile import validate_profile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enrich", action="store_true", help="write broker-enriched catalog to stdout without DB access")
    args = parser.parse_args()
    raw = sys.stdin.buffer.read(1024 * 1024 + 1)
    if not 0 < len(raw) <= 1024 * 1024:
        raise ValueError("invalid company profile catalog size")
    catalog = json.loads(raw)
    if catalog.get("schema_version") != 1 or not isinstance(catalog.get("profiles"), list):
        raise ValueError("invalid catalog")
    for profile in catalog["profiles"]:
        validate_profile(profile)
    if args.enrich:
        from dotenv import load_dotenv
        from tinvest_snapshot import broker_request

        load_dotenv(Path(__file__).resolve().parents[2] / ".env")
        token = os.environ["T_INVEST_TOKEN"]
        for profile in catalog["profiles"]:
            uid = profile["instrument_uid"]
            result = broker_request("InstrumentsService/ShareBy", {"idType": "INSTRUMENT_ID_TYPE_UID", "id": uid}, token)
            instrument = result["instrument"]
            if instrument["uid"] != uid or instrument["ticker"] != profile["ticker"]:
                raise ValueError("broker returned a different instrument")
            profile["instrument_name"] = instrument["name"]
            profile["metadata_captured_at"] = datetime.now(UTC).isoformat()
            validate_profile(profile)
        print(json.dumps(catalog, ensure_ascii=False))
    else:
        from profile_store import ProfileStore

        store = ProfileStore()
        store.initialize()
        store.ingest(catalog["profiles"])


if __name__ == "__main__":
    main()
