"""Opt-in live regression of the 15 free-text geopolitical hypotheses.

Usage from a host with a reachable Gateway:
    python3 scripts/probe_geopolitical_scenarios.py --base-url http://127.0.0.1:8081 --output /tmp/geopolitical-runs.json

From the running Compose network (no host port required):
    docker exec -i t-simulation-recommendations-gateway-1 .venv/bin/python \
      -c "$(<scripts/probe_geopolitical_scenarios.py)" \
      --base-url http://127.0.0.1:8000 --source - --json-stdout \
      < docs/stage-3/geopolitical-stress-scenarios.md

This intentionally never runs in CI: real LLM calls and persistent run records cost resources.
"""

import argparse
import calendar
import hashlib
import json
import math
import re
import sys
import time
from datetime import date
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

SCENARIOS = Path(globals().get("__file__", "scripts/probe_geopolitical_scenarios.py")).resolve().parents[1] / "docs/stage-3/geopolitical-stress-scenarios.md"
TERMINAL = {"complete", "partial", "blocked", "failed"}
TANKER_CONTROL = 106
CORPUS_SHA256 = "fccb9132650faee73ef0e50d22a20ac66e00667ed1b617bc828ae23536344462"
SCOPES = {"tankerFlow": "tanker_flow", "tankerSensitivity": "tanker_sensitivity", "gasCapacity": "gas_capacity",
          "statedTransfers": "stated_transfers", "issuerInterest": "issuer_interest", "fixedBaseCost": "fixed_base_cost",
          "scopedQuantity": "scoped_quantity", "cohortSensitivity": "cohort_sensitivity"}
COHORTS = {1: "UKRAINE_MOLDOVA_FREIGHT", 2: "TURKEY_ARMENIA_FREIGHT", 3: "SERBIA_INFRASTRUCTURE_FINANCING",
           4: "EU_CIVILIAN_TRADE_ELIGIBILITY", 7: "CHINA_TAIWAN_DIRECT_FREIGHT", 8: "ELECTRONICS_TARIFF_SAVINGS",
           13: "PHILIPPINES_RICE_DEMAND_COVERAGE"}
# Independently pinned acceptance contract. Do not derive these from the report producer.
COHORT_BASES = {
    1: ("Эталонный объём грузов рассматриваемой группы за условное окно", "Доля объёма с новым доступом",
        "Доля нового доступа, реализованная в перевозках"),
    2: ("Эталонный объём грузов, потенциально следующих через эту границу", "Доля грузов, допущенная к наземному проходу",
        "Доля допущенных грузов, реально выбравшая проход"),
    3: ("Эталонная стоимость пула инфраструктурных проектов", "Доля стоимости проектов, получивших право на финансирование ЕС",
        "Доля допустимой стоимости, которую финансирует ЕС"),
    4: ("Эталонный объём рассматриваемой гражданской торговли за два года перемирия",
        "Доля ранее ограниченного оборота, которую разрешили", "Доля разрешённого оборота при прочих действующих ограничениях"),
    7: ("Эталонный объём грузов между Китаем и Тайванем, а не объём мировой торговли", "Доля грузов, пригодных для прямого сообщения",
        "Доля пригодных грузов, переключившаяся на прямой маршрут"),
    8: ("Эталонная таможенная стоимость электроники по одному направлению торговли", "Доля таможенной стоимости под отменёнными пошлинами",
        "Снижение адвалорной ставки в процентных пунктах"),
    13: ("Весь не объявленный объём экстренного спроса Филиппин за тот же месяц",
         "Доля спроса, потенциально покрываемая доступным индийским рисом", "Доля потенциального объёма, реализованная в поставках"),
}
SCOPED_QUANTITY = {
    9: ("OPEC_PLUS_QUOTA_REDUCTION", (1, 3, 5)),
    10: ("BOSPORUS_OIL_TANKER_FLOW", (5, 15, 30)),
    12: ("EU_RUSSIAN_LNG_CONTRACT_ELIGIBILITY", (25, 50, 75)),
    14: ("PANAMA_CONTRACT_RETURN_ELIGIBILITY", (25, 50, 75)),
}
MAGHREB = {
    "2025-06-05": (359, 4, 2.54, "082f958c0da1aeb4396e7730357751e625d725e63a75173cc39588ed0109462a",
                   "Algeria/algeria.pdf"),
    "2023-03-02": (424, 6, 3.0, "e44b313e6202c9d82088124e9b5f8ee6627b24a6cc203ddde6ace48b929b63d1",
                   "algeria/archive/pdf/algeria_2023.pdf"),
}
TANKER_REF = {"id": "insured_tanker_transit", "version": 1,
              "sha256": "828d8830dc30bbfcb828ce31cb55ddefb758295ff4b869cb56741bb448b230ff"}


def parse_scenarios(source):
    rows = [(int(number), text.strip()) for number, text in
            re.findall(r"(?m)^([0-9]{1,2})\. (.+)$", source)]
    if [number for number, _ in rows] != list(range(1, 16)) or any(not text for _, text in rows):
        raise ValueError("expected exactly 15 consecutively numbered nonempty hypotheses")
    return rows


def request_json(url, *, data=None, headers=None, timeout=15):
    if data is not None:
        data = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=data, headers=headers or {})
    with urlopen(req, timeout=timeout) as response:
        return response.status, json.load(response)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _portfolio_shape(saved, passport, coverage):
    modeled, total = coverage.get("modeledPositions"), coverage.get("totalPositions")
    series = saved["series"]
    dates = [date.fromisoformat(point["date"]) for point in series]
    reconciled = all(math.isfinite(p[key]) for p in series for key in ("baseRub", "stressRub", "deltaRub"))
    return (saved.get("currency") == "RUB" and type(modeled) is int and type(total) is int and 0 < modeled <= total
            and bool(series) and dates == sorted(set(dates)) and coverage.get("comparisonDates") == len(series)
            and saved.get("end") == series[-1] and reconciled
            and all(math.isclose(p["stressRub"] - p["baseRub"], p["deltaRub"], abs_tol=0.02) for p in series)
            and all(re.fullmatch(r"[0-9a-f]{64}", passport.get(key, ""))
                    for key in ("snapshotSha256", "stressSha256"))
            and bool(date.fromisoformat(passport["marketCutoff"]) <= dates[0])
            and bool(passport.get("modules")) and all(m["id"] and type(m["version"]) is int and m["version"] > 0
                    and re.fullmatch(r"[0-9a-f]{64}", m["sha256"]) for m in passport["modules"]))


def check_target_decision(saved):
    report = saved["decision"]
    target = report["targetAllocation"]
    inputs = saved["series"]
    worlds = [report[name]["series"] for name in ("base", "stress")]
    if (not inputs or any(len(side) != len(inputs) for side in worlds)
            or not all(re.fullmatch(r"[0-9a-f]{64}", target[key]) for key in ("policySha256", "executionSha256"))
            or report["executionModel"] != "pre-shock-target-weights-lots-v1"):
        raise ValueError("invalid four-branch decision evidence")
    for mark, base, stress in zip(inputs, *worlds, strict=True):
        for branch, hold in ((base, mark["baseRub"]), (stress, mark["stressRub"])):
            if (branch["date"] != mark["date"] or not all(math.isfinite(branch[k]) for k in ("holdRub", "rebalanceRub", "deltaRub"))
                    or not math.isclose(branch["holdRub"], hold, rel_tol=0, abs_tol=.02)
                    or not math.isclose(branch["rebalanceRub"] - branch["holdRub"], branch["deltaRub"], rel_tol=0, abs_tol=.02)):
                raise ValueError("four-branch decision does not reconcile")
    return target["executionSha256"]


def check_saved(saved, run_id, number, text):
    passport, coverage = saved["passport"], saved["coverage"]
    if (saved.get("runId") != run_id or saved.get("scenarioId") != f"custom-{run_id}"
            or not isinstance(coverage, dict) or passport.get("selectionReason") != text):
        raise ValueError("saved report identity or provenance mismatch")
    fields = [key for key in SCOPES if key in saved]
    if len(fields) > 1:
        raise ValueError("mixed report scopes")
    field = fields[0] if fields else None
    scope = SCOPES[field] if field else "portfolio"
    basis = "unqualified"
    if scope == "portfolio":
        if not _portfolio_shape(saved, passport, coverage):
            raise ValueError("invalid portfolio report")
    elif scope != "issuer_interest" and (saved.get("series") or saved.get("positions")
            or {"currency", "end", "decision", "worst"} & saved.keys() or coverage.get("modeledPositions") != 0):
        raise ValueError("non-portfolio report contains portfolio metrics")
    if scope == "stated_transfers":
        if number != 15 or saved[field] != {"windowDays": 7, "completedTransfers": 0}:
            raise ValueError("incorrect stated outcome")
        basis = "text_sufficient"
    elif scope == "gas_capacity":
        gas = saved[field]
        ref = gas["reference"]
        cutoff = date.fromisoformat(ref["asOf"])
        editions = ref["editions"]
        volumes = gas["volumeBcm"]
        if (number != 11 or gas.get("months") != 6 or gas.get("utilization") != 0.5
                or ref.get("dataset") != "eia.maghreb_europe.reference_capacity" or passport.get("marketCutoff") != ref["asOf"]
                or len(editions) != 2 or len(volumes) != 2 or {row["editionDate"] for row in editions} != MAGHREB.keys()):
            raise ValueError("incorrect gas capacity scope")
        for row, volume in zip(editions, volumes, strict=True):
            value, table, expected, sha, path = MAGHREB[row["editionDate"]]
            if ((row["bcfPerYear"], row["sourceTable"], volume, row["sha256"]) != (value, table, expected, sha)
                    or row["sourceUrl"] != "https://www.eia.gov/international/content/analysis/countries_long/" + path
                    or not date.fromisoformat(row["editionDate"]) < date.fromisoformat(row["availableFrom"]) <= cutoff):
                raise ValueError("invalid gas capacity evidence")
        basis = "text_sufficient"
    elif scope == "tanker_sensitivity":
        sweep = saved[field]
        axes = (sweep["affectedPct"], sweep["cancelledWithinAffectedPct"])
        if (number != 6 or sweep.get("months") != 1 or sweep.get("parameterBasis") != "agent_illustrative"
                or not all(2 <= len(a) <= 5 and all(type(v) is int and 0 <= v <= 100 for v in a)
                           and a == sorted(set(a)) for a in axes)
                or sweep["points"] != [{"affectedPct": a, "cancelledWithinAffectedPct": c,
                                       "lostBpsOfBaseline": a * c} for a in axes[0] for c in axes[1]]):
            raise ValueError("invalid illustrative grid")
        basis = "agent_illustrative"
    elif scope == "cohort_sensitivity":
        value = saved[field]
        if (number not in COHORTS or value.get("channel") != COHORTS[number]
                or value.get("parameterBasis") != "agent_illustrative" or value.get("gridVersion") != "trade_cohort_v1"
                or tuple(value.get(key) for key in ("denominator", "firstAxis", "secondAxis")) != COHORT_BASES[number]
                or value.get("points") != [{"cohortSharePct": a, "withinCohortPct": b, "effectBpsOfBase": a * b}
                                          for a in (25, 50, 75) for b in ((1, 3, 5) if number == 8 else (20, 50, 80))]):
            raise ValueError("invalid cohort, measurement basis or arithmetic")
        basis = "agent_illustrative"
    elif scope == "scoped_quantity":
        quantity = saved[field]
        expected = SCOPED_QUANTITY.get(number)
        horizon = {9: (None, None, "one_month_after_relief"), 12: (None, "end_of_next_winter", None)}.get(number, (3, None, None))
        if (not expected or quantity.get("channel") != expected[0]
                or (quantity.get("months"), quantity.get("relativeEnd"), quantity.get("relativeStart")) != horizon
                or quantity.get("parameterBasis") != "agent_illustrative"
                or quantity.get("points") != [{"restrictedPct": p, "notRestrictedByThisMeasurePct": 100 - p}
                                              for p in expected[1]]):
            raise ValueError("incorrect scoped quantity or cohort")
        basis = "agent_illustrative"
    elif scope == "fixed_base_cost":
        cost = saved[field]
        bps = [point["rateDecreaseBps"] for point in cost["points"]]
        if (number != 5 or cost.get("channel") != "gulf_marine_insurance"
                or cost.get("parameterBasis") != "agent_illustrative" or cost.get("exposureUnits") != 1_000_000
                or bps != [5, 10, 25] or [p["savingsUnits"] for p in cost["points"]] != [500, 1000, 2500]):
            raise ValueError("invalid fixed-base cost sensitivity")
        basis = "agent_illustrative"
    elif scope == "tanker_flow" and number != TANKER_CONTROL:
        # The unchanged source text does not supply an absolute monthly baseline.
        raise ValueError("absolute tanker scope requires the separate explicit-input control")
    report = {key: saved[key] for key in (*SCOPES, "scenarioId", "coverage", "passport", "limitations",
                                         "end", "series", "positions", "currency") if key in saved}
    if scope == "portfolio" and saved.get("decision", {}).get("targetAllocation"):
        check_target_decision(saved)
        report["decision"] = saved["decision"]
    return {**report, "scope": scope, "inputBasis": basis, "evidenceSha256": digest(report)}


def summarize(runs, reviewed):
    originals = [row for row in runs if 1 <= row["number"] <= 15]
    if len({row["number"] for row in originals}) != len(originals):
        raise ValueError("duplicate original scenario numbers")
    ids = {key: [] for key in ("text_sufficient", "conditional", "verified_portfolio", "unqualified")}
    for row in originals:
        report = row.get("report", {})
        if row.get("report_error") or row["state"] not in ("complete", "partial") or not report:
            continue
        number = row["number"]
        basis = report.get("inputBasis")
        verified = (report.get("scope") == "portfolio" and str(number) in reviewed
                    and reviewed[str(number)] == report.get("evidenceSha256"))
        if basis == "text_sufficient":
            ids["text_sufficient"].append(number)
        elif basis in ("agent_illustrative", "user_confirmed"):
            ids["conditional"].append(number)
        elif not verified:
            ids["unqualified"].append(number)
        if verified:
            ids["verified_portfolio"].append(number)
    return {key: {"count": len(values), "scenarioIds": sorted(values)} for key, values in ids.items()}


def coverage_changes(current, previous):
    comparable = bool(current.get("configurationId")) and all(current.get(key) == previous.get(key) and key in previous
        for key in ("schemaVersion", "corpusSha256", "portfolioSnapshotId", "valuationDate", "configurationId"))
    if not comparable:
        return {"comparable": False}
    result = {}
    for key in ("text_sufficient", "conditional", "verified_portfolio"):
        now = set(current["acceptance"][key]["scenarioIds"])
        before = set(previous["acceptance"][key]["scenarioIds"])
        result[key] = {"gained": sorted(now - before), "lost": sorted(before - now)}
    return {"comparable": True, "changes": result}


def run(base_url, rows, *, poll_seconds=4, max_wait=900, request=request_json, check_report=check_saved):
    base_url = base_url.rstrip("/")
    _, catalog = request(base_url + "/api/v1/scenarios/prepared")
    snapshot = catalog["portfolioSnapshotId"]
    results = {number: {"number": number, "description": text, "textSha256": digest(text)} for number, text in rows}
    if len(results) != len(rows):
        raise ValueError("duplicate scenario numbers")
    deadline = time.monotonic() + max_wait
    for index, (number, text) in enumerate(rows):
        if index and time.monotonic() >= deadline:
            results[number]["state"] = "not_started"
            continue
        try:
            status, reply = request(base_url + "/api/v1/runs", data={
                "portfolioSnapshotId": snapshot, "description": text,
            }, headers={"Content-Type": "application/json", "Idempotency-Key": str(uuid4())})
            if status != 202 or reply.get("state") != "queued":
                raise ValueError(f"unexpected submission response: {status}")
            run_id, receipt = reply["runId"], reply["reportReceipt"]
            record = results[number]
            record.update(runId=run_id, state="queued")
        except (HTTPError, URLError, KeyError, ValueError, TimeoutError) as exc:
            results[number].update(state="submit_error", code=type(exc).__name__)
            continue
        # One live run at a time: do not flood the LLM Gateway or queue with 15 jobs.
        while time.monotonic() < deadline:
            try:
                status, reply = request(base_url + "/api/v1/runs/" + run_id,
                                        headers={"X-Report-Receipt": receipt})
                if status != 200 or reply.get("runId") != run_id:
                    raise ValueError("unexpected run status response")
                record.update(state=reply["state"], code=reply.get("code", ""),
                              detail=reply.get("detail", ""))
                if reply["state"] in TERMINAL:
                    break
            except (HTTPError, URLError, KeyError, ValueError, TimeoutError):
                # A transient status read does not restart a run; retry within the deadline.
                pass
            time.sleep(min(poll_seconds, max(0, deadline - time.monotonic())))
        if record["state"] not in TERMINAL:
            record["state"] = "timeout"
        elif record["state"] in {"complete", "partial"}:
            try:
                status, saved = request(base_url + "/api/v1/reports/" + run_id,
                                        headers={"X-Report-Receipt": receipt})
                if status != 200:
                    raise ValueError("unexpected saved report status")
                record["report"] = check_report(saved, run_id, number, text)
            except (HTTPError, URLError, KeyError, ValueError, TypeError, AttributeError, OverflowError, TimeoutError) as exc:
                record["report_error"] = type(exc).__name__
    return {"portfolioSnapshotId": snapshot, "valuationDate": catalog.get("valuationDate"),
            "runs": list(results.values())}


def check_tanker_control(record, month):
    report = record.get("report", {})
    flow = report.get("tankerFlow", {})
    passport = report.get("passport", {})
    year, number = map(int, month.split("-"))
    days = calendar.monthrange(year, number)[1]
    expected = [{"date": f"{month}-{day:02d}", "baselineMbd": 12, "retainedMbd": 10.5}
                for day in range(1, days + 1)]
    return (record.get("state") == "partial" and "report_error" not in record
            and report.get("scope") == "tanker_flow"
            and flow.get("scope") == {"startDate": month + "-01", "baselineMbd": 12,
                                     "affectedShare": 0.5, "cancelledShareOfAffected": 0.25}
            and flow.get("days") == expected and flow.get("lostMillionBbl") == 1.5 * days
            and report.get("coverage", {}).get("comparisonDates") == days
            and passport.get("modules") == [TANKER_REF]
            and passport.get("selectionReason") == record.get("description"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="Reachable recommendations Gateway URL")
    parser.add_argument("--source", default=str(SCENARIOS), help="Scenario markdown file, or - for stdin")
    parser.add_argument("--output", type=Path, help="Optional JSON result file; no report receipts are saved")
    parser.add_argument("--max-wait", type=int, default=900, help="Maximum time in seconds to poll all runs")
    parser.add_argument("--json-stdout", action="store_true", help="Write the result JSON to stdout and summaries to stderr")
    parser.add_argument("--require-full-target-reports", type=int, default=0, metavar="N",
                        help="Require N four-branch reports with complete portfolio coverage and one fixed execution")
    parser.add_argument("--require-portfolio-reports", type=int, default=0, metavar="N",
                        help="Fail unless N saved valuations match an independently reviewed evidence digest")
    parser.add_argument("--reviewed-valuations", type=Path, help="JSON object mapping original IDs to reviewed evidence digests")
    parser.add_argument("--require-text-report", type=int, action="append", default=[], choices=range(1, 16), metavar="ID")
    parser.add_argument("--require-conditional-report", type=int, action="append", default=[], choices=range(1, 16), metavar="ID")
    parser.add_argument("--configuration-id", help="Stable label for comparable settings (e.g. data cut and auto-parameter mode)")
    parser.add_argument("--compare-to", type=Path, help="Prior acceptance artifact to compare, by original scenario ID")
    parser.add_argument("--tanker-control-month", metavar="YYYY-MM",
                        help="Also require a saved factor-only control for #6 using synthetic explicit inputs")
    args = parser.parse_args(argv)
    if args.max_wait < 0:
        parser.error("--max-wait must be nonnegative")
    if not 0 <= args.require_full_target_reports <= 15:
        parser.error("--require-full-target-reports must be between 0 and 15")
    if not 0 <= args.require_portfolio_reports <= 15:
        parser.error("--require-portfolio-reports must be between 0 and 15")
    source = sys.stdin.read() if args.source == "-" else Path(args.source).read_text(encoding="utf-8")
    rows = parse_scenarios(source)
    if digest(rows) != CORPUS_SHA256:
        parser.error("original geopolitical scenario texts do not match the pinned corpus")
    reviewed = json.loads(args.reviewed_valuations.read_text()) if args.reviewed_valuations else {}
    if not isinstance(reviewed, dict) or any(key not in {str(n) for n, _ in rows}
            or not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for key, value in reviewed.items()):
        parser.error("expected reviewed valuations mapping original IDs to SHA-256 digests")
    month = args.tanker_control_month
    if month is not None:
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", month) or not 2022 <= date.fromisoformat(month + "-01").year <= 9998:
                raise ValueError
        except ValueError:
            parser.error("--tanker-control-month must be YYYY-MM in 2022..9998 and after the portfolio date")
        rows.append((TANKER_CONTROL, dict(rows)[6] + f"\nУсловные параметры Ормуза: месяц {month}; "
                     "танкерный поток 12 млн барр./сутки; затронуто 50% базового объёма; "
                     "после замещения отменено 25% затронутого объёма."))
    result = run(args.base_url, rows, max_wait=args.max_wait)
    if month is not None:
        control = result["runs"].pop()
        result["tankerControl"] = {**control, "passed": check_tanker_control(control, month)}
    result["schemaVersion"] = 2
    result["corpusSha256"] = CORPUS_SHA256
    result["configurationId"] = args.configuration_id
    coverage = result["acceptance"] = summarize(result["runs"], reviewed)
    target_reports = [row for row in result["runs"] if not row.get("report_error") and row.get("report", {}).get("decision")]
    full_target = [row["number"] for row in target_reports if row["report"]["coverage"].get("endBaseValueShare") == 1
                   and row["report"]["coverage"]["modeledPositions"] == row["report"]["coverage"]["totalPositions"]]
    executions = {row["report"]["decision"]["targetAllocation"]["executionSha256"] for row in target_reports}
    result["targetComparison"] = {"partialIds": sorted({row["number"] for row in target_reports} - set(full_target)),
                                  "fullIds": sorted(full_target), "commonExecution": len(executions) == 1}
    if args.compare_to:
        result["comparison"] = coverage_changes(result, json.loads(args.compare_to.read_text(encoding="utf-8")))
    if args.output or args.json_stdout:
        document = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.write_text(document, encoding="utf-8")
        if args.json_stdout:
            print(document, end="")
    stream = sys.stderr if args.json_stdout else sys.stdout
    for record in result["runs"]:
        print(f'{record["number"]:2}: {record["state"]} {record.get("code", "")} {record.get("runId", "")}', file=stream)
    states = [record["state"] for record in result["runs"]]
    portfolio_reports = coverage["verified_portfolio"]["count"]
    if args.require_full_target_reports and (len(executions) != 1 or len(full_target) < args.require_full_target_reports):
        print(f"Portfolio acceptance failed: full four-branch reports {sorted(full_target)}; distinct executions: {len(executions)}.", file=stream)
        return 1
    print("; ".join(f"{key}: {value['count']} ({value['scenarioIds']})" for key, value in coverage.items()), file=stream)
    if args.compare_to:
        print(f"Coverage comparison: {json.dumps(result['comparison'], ensure_ascii=False)}", file=stream)
    print(f'blocked: {states.count("blocked")}; failed/unfinished: '
          f'{sum(state not in TERMINAL or state == "failed" for state in states)}', file=stream)
    for key, required in (("text_sufficient", args.require_text_report), ("conditional", args.require_conditional_report)):
        missing = sorted(set(required) - set(coverage[key]["scenarioIds"]))
        if missing:
            print(f"Acceptance failed: missing {key} scenarios {missing}.", file=stream)
            return 1
    if month is not None:
        print(f'Tanker control: {"passed" if result["tankerControl"]["passed"] else "failed"}', file=stream)
        if not result["tankerControl"]["passed"]:
            return 1
    if portfolio_reports < args.require_portfolio_reports:
        print(f"Acceptance failed: expected at least {args.require_portfolio_reports} saved portfolio reports.", file=stream)
        return 1
    return 0 if all(r["state"] in TERMINAL and r["state"] != "failed" and "report_error" not in r
                    for r in result["runs"]) else 1


if __name__ == "__main__":
    sys.exit(main())
