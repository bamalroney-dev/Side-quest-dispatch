"""Offline regression tests for the Milestone 1 package contract."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jsonschema import Draft202012Validator
from research.briefing import draft
from research.contract import SOURCE_NAMES
from research.disney_food_blog import SOURCE as DFB
from research.manifest import build
from research.storage import record_run, write_json
from research.validate import inspect
from scripts.epic_offers import active_offers
from research import gaming
from research.verification import verify
from test_collection import FixtureClient
from test_verification import candidate, storefront, GAME_URL

NOW = datetime(2026, 12, 6, 1, 30, tzinfo=timezone.utc)  # Dec 5 Central
DAY = "2026-12-05"
STAGES = dict.fromkeys(("history", "collection", "verification", "validation"), "success")

class ContractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    def read(self, name):
        return json.loads((self.directory / name).read_text(encoding="utf-8"))

    def put(self, name, value):
        write_json(self.directory / name, value)

    def package(self, failed=(), degraded=(), with_article=False):
        article = {"source": DFB, "title": "Fixture news", "summary": "Test",
                   "canonical_url": "https://www.disneyfoodblog.com/fixture",
                   "published_at": None, "collection_method": "feedburner"}
        batches = [([article] if with_article and name == DFB and name not in failed else [],
                    {"source": name, "status": "failed" if name in failed else "degraded" if name in degraded else "ok",
                     "method": None, "checks": []}) for name in sorted(SOURCE_NAMES)]
        if not record_run(self.directory, NOW.isoformat(), batches):
            return
        snapshot, report = self.read("latest.json"), self.read("source-health.json")
        verification = {"schema_version": 1, "run_id": snapshot["run_id"],
                        "collected_at": NOW.isoformat(), "checked_at": NOW.isoformat(), "articles": {}}
        self.put("claim-verification.json", verification)
        (self.directory / "briefing-draft.md").write_text(draft(snapshot, report, verification, now=NOW), encoding="utf-8")

    def validate(self, day=DAY):
        result = inspect(self.directory, day, now=NOW)
        self.put("validation-report.json", result)
        return result

    def test_formal_schemas(self):
        for path in Path(__file__).resolve().parents[1].glob("*.schema.json"):
            Draft202012Validator.check_schema(json.loads(path.read_text(encoding="utf-8")))

    def test_healthy_empty_collection_is_complete(self):
        self.package()
        result = self.validate()
        self.assertTrue(result["valid"], result)
        manifest = build(self.directory, STAGES, NOW)
        self.assertEqual(manifest["status"], "complete")
        self.assertEqual(manifest["briefing_date"], DAY)

    def test_single_failure_with_usable_records_is_partial(self):
        self.package(failed=("Epic Games Store",), with_article=True)
        self.assertTrue(self.validate()["valid"])
        self.assertEqual(build(self.directory, STAGES, NOW)["status"], "partial")

    def test_degraded_is_partial(self):
        self.package(degraded=(DFB,))
        self.assertTrue(self.validate()["valid"])
        self.assertEqual(build(self.directory, STAGES, NOW)["status"], "partial")

    def test_all_failed_is_blocked(self):
        self.package(failed=SOURCE_NAMES)
        self.assertFalse(self.validate()["valid"])
        self.assertFalse(build(self.directory, STAGES, NOW)["handoff_ready"])

    def test_wrong_date_is_blocked(self):
        self.package()
        self.assertFalse(self.validate("2026-12-06")["valid"])

    def test_missing_file(self):
        self.package()
        (self.directory / "claim-verification.json").unlink()
        self.assertFalse(self.validate()["valid"])

    def test_malformed_document(self):
        self.package()
        self.put("latest.json", [])
        self.assertFalse(self.validate()["valid"])

    def test_bad_article_schema_is_controlled(self):
        self.package(with_article=True)
        snapshot = self.read("latest.json")
        snapshot["articles"][0]["title"] = ""
        self.put("latest.json", snapshot)
        self.assertFalse(self.validate()["valid"])

    def test_wrong_source_is_blocked(self):
        self.package()
        report = self.read("source-health.json")
        report["sources"][0]["source"] = "Unknown source"
        self.put("source-health.json", report)
        self.assertFalse(self.validate()["valid"])

    def test_mismatched_verification(self):
        self.package()
        data = self.read("claim-verification.json")
        data["run_id"] += 1
        self.put("claim-verification.json", data)
        self.assertFalse(self.validate()["valid"])

    def test_dfb_missing_from_draft(self):
        self.package(with_article=True)
        path = self.directory / "briefing-draft.md"
        path.write_text(path.read_text().replace("https://www.disneyfoodblog.com/fixture", "https://www.disneyfoodblog.com/other"))
        result = self.validate()
        self.assertTrue(any("DFB draft missing" in error for error in result["errors"]), result)

    def test_corrupt_history(self):
        self.package()
        (self.directory / "history.sqlite3").write_bytes(b"not sqlite")
        self.assertFalse(self.validate()["valid"])

    def test_manifest_refuses_stale_validation_report(self):
        self.package()
        self.assertTrue(self.validate()["valid"])
        path = self.directory / "briefing-draft.md"
        path.write_text(path.read_text() + "\nChanged")
        self.assertFalse(build(self.directory, STAGES, NOW)["handoff_ready"])

    def test_failed_stage_blocks_valid_package(self):
        self.package()
        self.assertTrue(self.validate()["valid"])
        self.assertFalse(build(self.directory, {**STAGES, "history": "failure"}, NOW)["handoff_ready"])

    def test_prior_snapshot_after_failed_collection(self):
        self.package(with_article=True)
        self.package(failed=SOURCE_NAMES)
        self.assertFalse(self.validate()["valid"])

    def test_old_report_requires_explicit_intended_date_after_midnight(self):
        self.package()
        self.assertTrue(self.validate()["valid"])
        tomorrow = NOW + timedelta(days=1)
        self.assertFalse(build(self.directory, STAGES, tomorrow)["handoff_ready"])
        self.assertTrue(build(self.directory, STAGES, tomorrow, expected_date=DAY)["handoff_ready"])

    def test_duplicate_urls_are_blocked(self):
        self.package(with_article=True)
        snapshot = self.read("latest.json")
        snapshot["articles"].append(snapshot["articles"][0])
        self.put("latest.json", snapshot)
        result = self.validate()
        self.assertTrue(any("Duplicate" in error for error in result["errors"]), result)

    def test_real_verified_epic_offer_and_expiry(self):
        deadline = "2026-12-10T16:00:00+00:00"
        game = candidate(gaming.EPIC, GAME_URL, "Fixture Game", offer_window={
            "starts_at": "2026-11-26T16:00:00+00:00", "ends_at": deadline, "market": "US"})
        batches = [([game] if name == gaming.EPIC else [],
                    {"source": name, "status": "ok", "method": None, "checks": []})
                   for name in sorted(SOURCE_NAMES)]
        for _, source in batches:
            if source["source"] == gaming.EPIC:
                source["catalog_offers"] = active_offers(json.loads(storefront(deadline)), NOW)[0]
        self.assertTrue(record_run(self.directory, NOW.isoformat(), batches))
        snapshot, report = self.read("latest.json"), self.read("source-health.json")
        verification = verify(snapshot, report, FixtureClient(), NOW)
        self.assertEqual(verification["articles"][GAME_URL]["claims"]["claim_deadline"]["status"], "verified")
        self.put("claim-verification.json", verification)
        (self.directory / "briefing-draft.md").write_text(draft(snapshot, report, verification, now=NOW), encoding="utf-8")
        self.assertTrue(self.validate()["valid"])
        expired = inspect(self.directory, DAY, now=datetime.fromisoformat(deadline))
        self.assertTrue(any("Expired offer" in error for error in expired["errors"]), expired)
        verification["articles"][GAME_URL]["claims"]["current_price"].pop("evidence_url")
        self.put("claim-verification.json", verification)
        self.assertFalse(self.validate()["valid"])

    def test_recovered_history_is_partial_with_warning(self):
        self.package()
        self.assertTrue(self.validate()["valid"])
        self.put("history-report.json", {"schema_version": 1, "status": "recovered",
            "selected_run_id": 100, "snapshot_run_id": 3, "history_gap_possible": True,
            "attempts": [{"run_id": 101, "status": "failed", "error": "TimeoutExpired"},
                         {"run_id": 100, "status": "ok"}], "errors": [], "duration_seconds": 2.0})
        self.assertTrue(self.validate()["valid"])
        manifest = build(self.directory, STAGES, NOW)
        self.assertEqual(manifest["status"], "partial")
        self.assertTrue(manifest["handoff_ready"])
        self.assertTrue(manifest["warnings"])

    def test_failed_history_report_blocks_even_successful_stage(self):
        self.package()
        self.assertTrue(self.validate()["valid"])
        self.put("history-report.json", {"schema_version": 1, "status": "failed",
            "selected_run_id": None, "snapshot_run_id": None, "history_gap_possible": False,
            "attempts": [], "errors": ["History not restored"], "duration_seconds": 1.0})
        self.assertFalse(build(self.directory, STAGES, NOW)["handoff_ready"])

if __name__ == "__main__":
    unittest.main()
