import base64
import json
import os
import unittest
from subprocess import CompletedProcess
from unittest.mock import patch
from datetime import timedelta

from research.handoff_gate import check_package, producer_requires_manifest
from research.manifest import build
from research.delivery import build_index
from research.gaming import EPIC
from research.http import FetchError
from research.verification import verify
from test_verification import candidate, FixtureClient, GAME_URL
from research.storage import record_run
from research.contract import SOURCE_NAMES
from research.briefing import draft
from research.disney_food_blog import SOURCE as DFB
import test_reliability_contract as fixtures
from test_reliability_contract import NOW, STAGES

class HandoffGateTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ContractTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.directory = self.fixture.directory
        self.create_package()

    def create_package(self, *, epic=False):
        article = {"source": DFB, "title": "Fixture", "summary": "Test",
                   "canonical_url": "https://www.disneyfoodblog.com/fixture", "published_at": None,
                   "collection_method": "feedburner"}
        batches = [([article] if source == DFB else [], {"source": source, "status": "ok",
                    "method": None, "checks": [], "attempted": True, "duration_seconds": 0.1})
                   for source in sorted(SOURCE_NAMES)]
        if epic:
            for records, source in batches:
                if source["source"] == EPIC:
                    source.update(catalog_validated=True, coverage="active_offers", coverage_diagnostics_version=1)
                    records.append(candidate(EPIC, GAME_URL, "Fixture Game", offer_window={
                        "starts_at": "2026-12-01T16:00:00+00:00", "ends_at": "2026-12-10T16:00:00+00:00",
                        "market": "US"}))
        record_run(self.directory, NOW.isoformat(), batches)
        snapshot = self.fixture.read("latest.json")
        health = self.fixture.read("source-health.json")
        verification = verify(snapshot, health, FixtureClient(FetchError("HTTP 403", 1, 403)), NOW)
        self.fixture.put("claim-verification.json", verification)
        (self.directory / "briefing-draft.md").write_text(draft(snapshot, health, verification, now=NOW), encoding="utf-8")
        self.fixture.put("history-report.json", {"schema_version": 1, "status": "restored",
            "selected_run_id": 10, "snapshot_run_id": 1, "history_gap_possible": False,
            "attempts": [{"run_id": 10, "status": "ok"}], "errors": [], "duration_seconds": 1})
        self.fixture.put("execution-report.json", {"schema_version": 1, "started_at": NOW.isoformat(),
            "finished_at": NOW.isoformat(), "duration_seconds": 0.5, "source_budget_seconds": 120,
            "collection_budget_seconds": 660, "usable": True,
            "sources": [{"source": item["source"], "status": item["status"], "attempted": True,
                         "records": item["records"], "duration_seconds": 0.1, "execution_error": None}
                        for item in health["sources"]]})
        self.assertTrue(self.fixture.validate()["valid"])
        with patch.dict(os.environ, {"GITHUB_RUN_ID": "123", "GITHUB_SHA": "abc", "GITHUB_REF": "refs/heads/main"}):
            self.fixture.put("run-manifest.json", build(self.directory, STAGES, NOW))

    def test_failed_epic_recheck_reaches_delivery_index(self):
        self.create_package(epic=True)
        index = build_index(self.directory, "owner/repo", 123, "abc", "refs/heads/main", 500, "primary", now=NOW)
        self.assertTrue(index["handoff_ready"])
        self.assertEqual(index["status"], "partial")
        self.assertIn("HTTP 403", index["warnings"][0])
        body = (self.directory / "briefing-draft.md").read_text()
        self.assertNotIn(GAME_URL, body)
        self.assertIn("disneyfoodblog.com/fixture", body)

    def gate(self, **kwargs):
        return check_package(self.directory, 123, "abc", "refs/heads/main", now=NOW, **kwargs)

    def test_valid_package_and_later_review(self):
        self.assertEqual(self.gate()["status"], "complete")
        self.assertTrue(check_package(self.directory, 123, "abc", "refs/heads/main",
                                      now=NOW+timedelta(days=1))["handoff_ready"])

    def test_missing_manifest_only_allowed_for_legacy(self):
        (self.directory / "run-manifest.json").unlink()
        self.assertIsNone(self.gate(require=False))
        with self.assertRaises(ValueError):
            self.gate()

    def test_failed_manifest_is_blocked(self):
        manifest = self.fixture.read("run-manifest.json")
        manifest.update(status="failed", handoff_ready=False, errors=["failed"])
        self.fixture.put("run-manifest.json", manifest)
        with self.assertRaises(ValueError):
            self.gate()

    def test_modified_artifact_is_blocked(self):
        path = self.directory / "briefing-draft.md"
        path.write_text(path.read_text() + "changed")
        with self.assertRaises(ValueError):
            self.gate()

    def test_modified_history_diagnostics_are_blocked(self):
        history = self.fixture.read("history-report.json")
        history["duration_seconds"] = 99
        self.fixture.put("history-report.json", history)
        with self.assertRaises(ValueError):
            self.gate()

    def test_wrong_producer_rejected(self):
        with self.assertRaises(ValueError):
            check_package(self.directory, 124, "abc", "refs/heads/main", now=NOW)

    def test_producer_marker_is_read_from_immutable_revision(self):
        for content, expected in (("# RELIABILITY_CONTRACT_V1", True), ("legacy", False)):
            def command(*args):
                self.assertTrue(args[-1].endswith("?ref=abc"))
                return CompletedProcess(args, 0, json.dumps({"content": base64.b64encode(content.encode()).decode()}))
            self.assertEqual(producer_requires_manifest("owner/repo", {"head_sha": "abc"}, command), expected)

    def test_execution_diagnostics_must_reconcile(self):
        execution = self.fixture.read("execution-report.json")
        execution["sources"][0]["records"] += 1
        self.fixture.put("execution-report.json", execution)
        result = self.fixture.validate()
        self.assertFalse(result["valid"])
        self.assertTrue(any("Execution diagnostics mismatch" in error for error in result["errors"]))

    def test_missing_diagnostics_cannot_finalize_new_producer(self):
        (self.directory / "execution-report.json").unlink()
        self.assertTrue(self.fixture.validate()["valid"])
        self.assertFalse(build(self.directory, STAGES, NOW, require_diagnostics=True)["handoff_ready"])
