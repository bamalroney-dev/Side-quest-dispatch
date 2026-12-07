import base64
import json
import os
import unittest
from subprocess import CompletedProcess
from unittest.mock import patch
from datetime import timedelta

from research.handoff_gate import check_package, producer_requires_manifest
from research.manifest import build
import test_reliability_contract as fixtures
from test_reliability_contract import NOW, STAGES

class HandoffGateTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ContractTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.directory = self.fixture.directory
        self.fixture.package(with_article=True)
        self.fixture.put("history-report.json", {"schema_version": 1, "status": "restored",
            "selected_run_id": 10, "snapshot_run_id": 1, "history_gap_possible": False,
            "attempts": [{"run_id": 10, "status": "ok"}], "errors": [], "duration_seconds": 1})
        self.fixture.put("execution-report.json", {"schema_version": 1, "sources": []})
        self.assertTrue(self.fixture.validate()["valid"])
        with patch.dict(os.environ, {"GITHUB_RUN_ID": "123", "GITHUB_SHA": "abc", "GITHUB_REF": "refs/heads/main"}):
            self.fixture.put("run-manifest.json", build(self.directory, STAGES, NOW))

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
