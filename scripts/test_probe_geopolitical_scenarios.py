"""Offline regression for the live probe (no Gateway, LLM or network)."""

import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("geopolitical_probe", HERE / "probe_geopolitical_scenarios.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
SCENARIOS = HERE.parent / "docs/stage-3/geopolitical-stress-scenarios.md"


class ProbeTests(unittest.TestCase):
    def test_scenario_list_is_complete_and_stable(self):
        rows = probe.parse_scenarios(SCENARIOS.read_text(encoding="utf-8"))
        self.assertEqual(len(rows), 15)
        self.assertEqual(probe.digest(rows), probe.CORPUS_SHA256)
        changed = [(number, text + ("!" if number == 1 else "")) for number, text in rows]
        self.assertNotEqual(probe.digest(changed), probe.CORPUS_SHA256)
        self.assertIn("но не для пассажиров", rows[1][1])
        self.assertIn("Размер сокращения заранее не объявлен", rows[8][1])
        self.assertIn("ни одного перевода не успевают провести", rows[14][1])
        with self.assertRaises(ValueError):
            probe.parse_scenarios("1. Один сценарий\n")
        with self.assertRaises(ValueError):
            probe.parse_scenarios(SCENARIOS.read_text(encoding="utf-8").replace("15. ", "14. "))

    def test_all_fifteen_sent_as_exact_independent_hypotheses(self):
        rows = probe.parse_scenarios(SCENARIOS.read_text(encoding="utf-8"))
        received, receipts = [], []

        def fake_request(url, *, data=None, headers=None, timeout=15):
            if url.endswith("/api/v1/scenarios/prepared"):
                return 200, {"portfolioSnapshotId": "snapshot", "valuationDate": "2026-11-28"}
            if url.endswith("/api/v1/runs"):
                received.append(data["description"])
                self.assertEqual(data["portfolioSnapshotId"], "snapshot")
                self.assertIn("Idempotency-Key", headers)
                return 202, {"runId": f"run-{len(received)}", "reportReceipt": f"secret-{len(received)}",
                             "state": "queued"}
            receipts.append(headers["X-Report-Receipt"])
            return 200, {"runId": url.rsplit("/", 1)[-1], "state": "blocked", "code": "planning_gap",
                         "detail": "Нет проверенной модели."}

        with patch.object(probe.time, "sleep"):
            result = probe.run("http://localhost:8000/", rows, request=fake_request, max_wait=60)
        self.assertEqual(received, [text for _, text in rows])
        self.assertEqual(receipts, [f"secret-{i}" for i in range(1, 16)])
        self.assertTrue(all(item["state"] == "blocked" for item in result["runs"]))
        self.assertNotIn("secret-", str(result))

    def test_completed_run_is_verified_by_reading_its_report_without_leaking_receipt(self):
        def fake_request(url, *, data=None, headers=None, timeout=15):
            if url.endswith("/api/v1/scenarios/prepared"):
                return 200, {"portfolioSnapshotId": "snapshot"}
            if url.endswith("/api/v1/runs"):
                return 202, {"runId": "run-1", "reportReceipt": "secret", "state": "queued"}
            self.assertEqual(headers, {"X-Report-Receipt": "secret"})
            if url.endswith("/reports/run-1"):
                return 200, {"runId": "run-1", "scenarioId": "custom-run-1", "series": [1], "issuerInterest": {"delta": 5},
                             "coverage": {"modeledPositions": 0}, "passport": {"selectionReason": "Тест"}}
            return 200, {"runId": "run-1", "state": "partial"}

        record = probe.run("http://localhost:8000", [(1, "Тест")], request=fake_request)["runs"][0]
        self.assertEqual(record["report"]["scope"], "issuer_interest")
        self.assertEqual(record["report"]["coverage"]["modeledPositions"], 0)
        self.assertNotIn("secret", str(record))

    def test_stated_transfer_report_is_not_portfolio_and_cannot_replace_the_text(self):
        def fake_request(url, **kwargs):
            if url.endswith("/api/v1/scenarios/prepared"):
                return 200, {"portfolioSnapshotId": "snapshot"}
            if url.endswith("/api/v1/runs"):
                return 202, {"runId": "run-1", "reportReceipt": "secret", "state": "queued"}
            if url.endswith("/reports/run-1"):
                return 200, {"runId": "run-1", "scenarioId": "custom-run-1", "statedTransfers": {"windowDays": 7, "completedTransfers": 0},
                             "coverage": {"modeledPositions": 0}, "passport": {"selectionReason": "Точный текст"}}
            return 200, {"runId": "run-1", "state": "partial"}

        record = probe.run("http://localhost:8000", [(15, "Точный текст")], request=fake_request)["runs"][0]
        self.assertEqual(record["report"]["scope"], "stated_transfers")
        self.assertNotIn("report_error", record)
        changed = probe.run("http://localhost:8000", [(15, "Другой текст")], request=fake_request)["runs"][0]
        self.assertEqual(changed["report_error"], "ValueError")

    def test_saved_grid_and_stated_outcome_have_distinct_counters(self):
        grid = {"months": 1, "parameterBasis": "agent_illustrative", "affectedPct": [20, 40],
                "cancelledWithinAffectedPct": [10, 20], "points": [
                    {"affectedPct": a, "cancelledWithinAffectedPct": c, "lostBpsOfBaseline": a * c}
                    for a in (20, 40) for c in (10, 20)]}
        common = {"runId": "run", "scenarioId": "custom-run", "passport": {"selectionReason": "Точный текст"},
                  "coverage": {"modeledPositions": 0}}
        stated = {"windowDays": 7, "completedTransfers": 0}
        cases = ((6, {"tankerSensitivity": grid}), (15, {"statedTransfers": stated}))
        accepted = [{"number": n, "state": "partial", "report": probe.check_saved({**common, **extra}, "run", n, "Точный текст")}
                    for n, extra in cases]
        summary = probe.summarize(accepted + [{**accepted[0], "number": 106}], {})
        self.assertEqual(summary["conditional"]["scenarioIds"], [6])
        self.assertEqual(summary["text_sufficient"]["scenarioIds"], [15])
        self.assertEqual(summary["verified_portfolio"]["count"], 0)
        with self.assertRaises(ValueError):
            probe.check_saved({**common, "tankerSensitivity": grid, "statedTransfers": stated}, "run", 6, "Точный текст")
        grid["points"][0]["lostBpsOfBaseline"] = 0
        with self.assertRaises(ValueError):
            probe.check_saved({**common, "tankerSensitivity": grid}, "run", 6, "Точный текст")
        with self.assertRaises(ValueError):
            probe.summarize(accepted + [accepted[0]], {})

    def test_trade_cohort_requires_reviewed_measurement_basis(self):
        corpus = dict(probe.parse_scenarios(SCENARIOS.read_text(encoding="utf-8")))
        artifact = SCENARIOS.parent / "artifacts/geopolitical-all15-local-acceptance.json"
        runs = {row["number"]: row for row in json.loads(artifact.read_text(encoding="utf-8"))["runs"]}
        self.assertEqual(set(probe.COHORTS), set(probe.COHORT_BASES))
        for number in probe.COHORTS:
            row = runs[number]
            report = {**row["report"], "runId": row["runId"]}
            self.assertEqual(probe.check_saved(report, row["runId"], number, corpus[number])["inputBasis"],
                             "agent_illustrative")
        row = runs[8]
        for field in ("denominator", "firstAxis", "secondAxis"):
            with self.subTest(field=field):
                value = {**row["report"]["cohortSensitivity"], field: runs[13]["report"]["cohortSensitivity"][field]}
                report = {**row["report"], "runId": row["runId"], "cohortSensitivity": value}
                with self.assertRaisesRegex(ValueError, "measurement basis"):
                    probe.check_saved(report, row["runId"], 8, corpus[8])

    def test_scoped_quantity_requires_correct_cohort_and_complements(self):
        run_id = "run"
        report = {"runId": run_id, "scenarioId": "custom-run", "passport": {"selectionReason": "Текст"},
                  "coverage": {"modeledPositions": 0}, "scopedQuantity": {
                      "channel": "PANAMA_CONTRACT_RETURN_ELIGIBILITY", "months": 3,
                      "parameterBasis": "agent_illustrative", "points": [
                          {"restrictedPct": n, "notRestrictedByThisMeasurePct": 100 - n} for n in (25, 50, 75)]}}
        self.assertEqual(probe.check_saved(report, run_id, 14, "Текст")["inputBasis"], "agent_illustrative")
        with self.assertRaises(ValueError):
            probe.check_saved(report, run_id, 10, "Текст")
        report["scopedQuantity"]["points"][0]["notRestrictedByThisMeasurePct"] = 100
        with self.assertRaises(ValueError):
            probe.check_saved(report, run_id, 14, "Текст")

    def test_gas_capacity_rejects_relabelled_editions_and_late_data(self):
        prefix = "https://www.eia.gov/international/content/analysis/countries_long/"
        volumes, editions = [], []
        for edition, (value, table, volume, sha, url) in probe.MAGHREB.items():
            editions.append({"editionDate": edition, "bcfPerYear": value, "sourceTable": table,
                             "sha256": sha, "sourceUrl": prefix + url, "availableFrom": "2026-12-05"})
            volumes.append(volume)
        gas = {"months": 6, "utilization": 0.5, "volumeBcm": volumes, "reference": {
            "dataset": "eia.maghreb_europe.reference_capacity", "asOf": "2026-12-05", "editions": editions}}
        report = {"runId": "run", "scenarioId": "custom-run", "passport": {
            "selectionReason": "Текст", "marketCutoff": "2026-12-05"}, "coverage": {"modeledPositions": 0}, "gasCapacity": gas}
        self.assertEqual(probe.check_saved(report, "run", 11, "Текст")["inputBasis"], "text_sufficient")
        volumes.reverse()
        with self.assertRaises(ValueError):
            probe.check_saved(report, "run", 11, "Текст")
        volumes.reverse()
        editions[0]["availableFrom"] = "2026-12-06"
        with self.assertRaises(ValueError):
            probe.check_saved(report, "run", 11, "Текст")

    def test_portfolio_coverage_is_not_independent_qualification(self):
        point = {"date": "2026-11-28", "baseRub": 30, "stressRub": 25, "deltaRub": -5}
        report = {"runId": "run", "scenarioId": "custom-run", "currency": "RUB", "series": [point], "end": point,
                  "passport": {"selectionReason": "Текст", "marketCutoff": "2026-11-27", "snapshotSha256": "a" * 64,
                               "stressSha256": "b" * 64, "modules": [probe.TANKER_REF]},
                  "coverage": {"modeledPositions": 1, "totalPositions": 2, "comparisonDates": 1}}
        saved = probe.check_saved(report, "run", 1, "Текст")
        runs = [{"number": 1, "state": "partial", "report": saved}]
        self.assertEqual(probe.summarize(runs, {})["unqualified"]["scenarioIds"], [1])
        self.assertEqual(probe.summarize(runs, {"1": saved["evidenceSha256"]})["verified_portfolio"]["scenarioIds"], [1])
        point["deltaRub"] = 5
        with self.assertRaises(ValueError):
            probe.check_saved(report, "run", 1, "Текст")

    def test_blocked_diagnostics_are_not_acceptance(self):
        rows = [{"number": i, "state": "blocked"} for i in range(1, 16)]
        with (patch.object(probe, "run", return_value={"runs": rows}), patch("builtins.print")):
            self.assertEqual(probe.main(["--base-url", "http://unused.test"]), 0)
            self.assertEqual(probe.main(["--base-url", "http://unused.test", "--require-text-report", "15"]), 1)

    def test_same_count_replacement_is_visible_and_cutoffs_do_not_mix(self):
        start = {"schemaVersion": 2, "corpusSha256": probe.CORPUS_SHA256, "portfolioSnapshotId": "s",
                 "valuationDate": "2026-11-28", "configurationId": "auto-1"}
        empty = {"scenarioIds": []}
        before = {**start, "acceptance": {"text_sufficient": empty, "verified_portfolio": empty,
                                          "conditional": {"scenarioIds": [6]}}}
        after = {**before, "acceptance": {**before["acceptance"], "conditional": {"scenarioIds": [5]}}}
        self.assertEqual(probe.coverage_changes(after, before)["changes"]["conditional"], {"gained": [5], "lost": [6]})
        self.assertEqual(probe.coverage_changes({**after, "valuationDate": "2026-12-05"}, before), {"comparable": False})
        self.assertEqual(probe.coverage_changes({**after, "configurationId": None}, before), {"comparable": False})

    def test_release_threshold_does_not_count_non_portfolio_reports(self):
        rows = [{"number": i, "state": "partial", "report": {"scope": "issuer_interest"}} for i in range(1, 16)]
        with (patch.object(probe, "run", return_value={"runs": rows}), patch("builtins.print")):
            self.assertEqual(probe.main(["--base-url", "http://unused.test", "--require-portfolio-reports", "1"]), 1)

    def test_tanker_control_checks_every_day_and_exact_provenance(self):
        month = "2028-02"
        report = {"scope": "tanker_flow", "tankerFlow": {
            "scope": {"startDate": "2028-02-01", "baselineMbd": 12,
                      "affectedShare": 0.5, "cancelledShareOfAffected": 0.25},
            "days": [{"date": f"{month}-{i:02d}", "baselineMbd": 12, "retainedMbd": 10.5}
                     for i in range(1, 30)], "lostMillionBbl": 43.5},
            "coverage": {"comparisonDates": 29},
            "passport": {"modules": [probe.TANKER_REF], "selectionReason": "Тест"}}
        row = {"state": "partial", "description": "Тест", "report": report}
        self.assertTrue(probe.check_tanker_control(row, month))
        self.assertFalse(probe.check_tanker_control({**row, "description": "Другой сценарий"}, month))
        report["tankerFlow"]["days"][10]["retainedMbd"] = 10.6
        self.assertFalse(probe.check_tanker_control(row, month))

    def test_failed_control_does_not_replace_an_original_hypothesis(self):
        def fake_run(_, rows, **kwargs):
            self.assertEqual(rows[:15], probe.parse_scenarios(SCENARIOS.read_text(encoding="utf-8")))
            self.assertTrue(rows[-1][1].startswith(dict(rows)[6] + "\n"))
            return {"runs": [{"number": n, "state": "blocked", "description": text} for n, text in rows]}

        with (patch.object(probe, "run", side_effect=fake_run), patch("builtins.print")):
            self.assertEqual(probe.main(["--base-url", "http://unused.test", "--tanker-control-month", "2027-01"]), 1)

    def test_timeout_does_not_resubmit_or_publish_a_report(self):
        calls = []

        def fake_request(url, *, data=None, headers=None, timeout=15):
            calls.append(url)
            if url.endswith("/api/v1/scenarios/prepared"):
                return 200, {"portfolioSnapshotId": "snapshot"}
            if url.endswith("/api/v1/runs"):
                return 202, {"runId": "run-1", "reportReceipt": "secret", "state": "queued"}
            return 200, {"runId": "run-1", "state": "preparing"}

        result = probe.run("http://localhost:8000", [(1, "Текст гипотезы")],
                           request=fake_request, max_wait=0)
        self.assertEqual(result["runs"][0]["state"], "timeout")
        self.assertEqual(sum(url.endswith("/api/v1/runs") for url in calls), 1)


if __name__ == "__main__":
    unittest.main()
