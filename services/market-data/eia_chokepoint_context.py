"""Extract context from a pinned, operator-captured EIA primary publication.

This never writes Market Data or treats the page's update label as point-in-time
proof. The three historical aggregates are not inputs for monthly shocks.
"""

import argparse
import hashlib
import hmac
import json
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import Request, build_opener

from gpr_data import NoRedirect

SOURCE = "https://www.eia.gov/international/analysis/special-topics/World_Oil_Transit_Chokepoints"
TABLES = {
    3: (6, "strait_of_hormuz", "Total oil flows through the Strait of Hormuz", "1H25", "calendar_half_year"),
    6: (10, "bosporus_strait", "Total oil flows through the Bosporus Strait", "1H25", "calendar_half_year"),
    7: (14, "panama_canal", "Panama Canal total oil", "FY 2025", "fiscal_year"),
}
LIMIT = 1024 * 1024


class Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.table = self.row = self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            if self.table is not None:
                raise ValueError("unexpected nested EIA table")
            self.table = []
        elif self.table is not None and tag == "tr":
            self.row = []
        elif self.table is not None and tag == "caption":
            self.row, self.cell = [], []
        elif self.row is not None and tag in {"th", "td"}:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in {"th", "td"} and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "caption" and self.cell is not None:
            self.table.append([" ".join("".join(self.cell).split())])
            self.cell = self.row = None
        elif tag == "tr" and self.row is not None:
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.tables.append(self.table)
            self.table = None


def extract(raw, expected_sha256):
    sha = hashlib.sha256(raw).hexdigest()
    if len(raw) > LIMIT or not hmac.compare_digest(sha, expected_sha256):
        raise ValueError("EIA snapshot does not match the pinned bytes or exceeds the size limit")
    parser = Tables()
    parser.feed(raw.decode("utf-8"))
    parser.close()
    output = []
    for number, (scenario, route, label, period, frequency) in TABLES.items():
        matches = [table for table in parser.tables if any(row and row[0] == label for row in table)]
        if len(matches) != 1:
            raise ValueError(f"missing or ambiguous EIA row: {label}")
        table, = matches
        rows = [row for row in table if row and row[0] == label]
        headers = [row for row in table if row and not row[0] and period in row[1:]]
        if (not any(len(row) == 1 and row[0].startswith(f"Table {number}.") for row in table)
                or ["million barrels per day"] not in table or len(rows) != 1 or len(headers) != 1
                or headers[0].count(period) != 1 or len(headers[0]) != len(rows[0])):
            raise ValueError(f"inconsistent EIA period or unit: {label}")
        value = float(rows[0][headers[0].index(period)])
        if not 0 < value < 100:
            raise ValueError(f"invalid EIA flow: {label}")
        output.append({"scenario": scenario, "route": route, "source_table": number, "source_row": label,
                       "source_period_label": period, "frequency": frequency, "unit": "mb/d", "value": value,
                       "use": "historical_context_only", "eligible_as_scenario_input": False})
    return {"source_url": SOURCE, "raw_sha256": sha, "historical_availability_verified": False,
            "observations": output}


def download_primary():
    """Fetch only the built-in EIA URL; never follow redirects from web content."""
    request = Request(SOURCE, headers={"User-Agent": "t-simulation-market-data", "Accept": "text/html"})
    with build_opener(NoRedirect()).open(request, timeout=20) as response:
        if response.geturl() != SOURCE or response.headers.get_content_type() != "text/html":
            raise ValueError("unexpected EIA response")
        data = response.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("EIA response exceeds the size limit")
    return data


def _write_json(path, payload):
    with path.open("x", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
        file.write("\n")


def capture_candidate(directory):
    if directory.exists():
        raise FileExistsError(directory)
    raw = download_primary()
    extracted = extract(raw, hashlib.sha256(raw).hexdigest())
    candidate = {"captured_at": datetime.now(UTC).isoformat(), "status": "unverified_context_candidate",
                 "extracted": extracted}
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "source.html").write_bytes(raw)
    _write_json(directory / "candidate.json", candidate)
    return candidate


def verify_candidate(directory):
    with (directory / "candidate.json").open("rb") as file:
        manifest = json.loads(file.read(LIMIT + 1))
    with (directory / "source.html").open("rb") as file:
        local = file.read(LIMIT + 1)
    if manifest.get("status") != "unverified_context_candidate":
        raise ValueError("expected an EIA candidate, not an approved series")
    extracted = extract(local, manifest["extracted"]["raw_sha256"])
    if manifest["extracted"] != extracted:
        raise ValueError("EIA candidate metadata differs from the original capture")
    fresh = download_primary()
    fresh_sha = hashlib.sha256(fresh).hexdigest()
    if not hmac.compare_digest(extracted["raw_sha256"], fresh_sha):
        raise ValueError("EIA source changed since capture; no verification receipt issued")
    receipt = {"verified_at": datetime.now(UTC).isoformat(), "source_url": SOURCE, "fresh_sha256": fresh_sha,
               "status": "rechecked_historical_context_only", "historical_availability_verified": False,
               "admitted_to_market_data": False}
    _write_json(directory / "verification.json", receipt)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--html", type=Path, help="Extract from a pinned file offline")
    modes.add_argument("--capture", type=Path, help="Fetch a candidate into a new directory")
    modes.add_argument("--verify", type=Path, help="Check a candidate via a second request to EIA")
    parser.add_argument("--sha256", help="Required for offline --html extraction")
    args = parser.parse_args(argv)
    if bool(args.html) != bool(args.sha256):
        parser.error("--html and --sha256 must be provided together")
    if args.html:
        with args.html.open("rb") as file:
            raw = file.read(LIMIT + 1)
        result = extract(raw, args.sha256)
    elif args.capture:
        result = capture_candidate(args.capture)
    else:
        result = verify_candidate(args.verify)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
