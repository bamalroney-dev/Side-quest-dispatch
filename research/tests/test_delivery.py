"""Recovery and compact-index tests using the existing validated package fixture."""
import json
import shutil
import unittest
from datetime import timedelta
from pathlib import Path
from subprocess import CompletedProcess, CalledProcessError

from research.delivery import build_index, probe, recovery_index
from research.storage import write_json
import test_handoff_gate as fixtures
from test_reliability_contract import NOW, DAY

REPO = "owner/repo"

def run(number=123, **changes):
    return dict({"id": number, "created_at": NOW.isoformat(), "head_sha": "abc",
                 "path": ".github/workflows/research-collection.yml", "head_branch": "main",
                 "status": "completed", "conclusion": "success", "event": "schedule",
                 "head_repository": {"full_name": REPO}}, **changes)

class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.HandoffGateTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.directory = self.fixture.directory

    def runner(self, runs, *, missing=False, corrupt=False, outage=False):
        def invoke(args, **kwargs):
            if args[1] == "api" and "/workflows/" in args[-1]:
                if outage:
                    raise CalledProcessError(1, args)
                payload = {"workflow_runs": runs}
            elif args[1] == "api":
                payload = {"artifacts": [] if missing else [{"name": "research-data", "id": 500, "expired": False}]}
            else:
                for path in self.directory.iterdir():
                    if path.is_file():
                        shutil.copyfile(path, Path(args[-1]) / path.name)
                if corrupt:
                    (Path(args[-1]) / "briefing-draft.md").write_text("corrupt")
                payload = {}
            return CompletedProcess(args, 0, stdout=json.dumps(payload))
        return invoke

    def test_valid_same_day_skips_recovery(self):
        result = probe(REPO, DAY, now=NOW, runner=self.runner([run()]))
        self.assertEqual(result["decision"], "skip")
        self.assertEqual(result["selected_run_id"], 123)
        self.assertEqual(result["artifact_id"], 500)

    def test_missing_artifact_requires_collection(self):
        result = probe(REPO, DAY, now=NOW, runner=self.runner([run()], missing=True))
        self.assertEqual(result["decision"], "collect")

    def test_corrupt_package_requires_collection(self):
        result = probe(REPO, DAY, now=NOW, runner=self.runner([run()], corrupt=True))
        self.assertEqual(result["decision"], "collect")

    def test_old_or_wrong_branch_not_eligible(self):
        result = probe(REPO, DAY, now=NOW, runner=self.runner([
            run(created_at=(NOW-timedelta(days=1)).isoformat()), run(124, head_branch="review")]))
        self.assertEqual(result["decision"], "collect")
        self.assertEqual(result["attempts"], [])

    def test_discovery_outage_fails_closed(self):
        with self.assertRaises(CalledProcessError):
            probe(REPO, DAY, now=NOW, runner=self.runner([], outage=True))

    def test_index_identifies_validated_package(self):
        index = build_index(self.directory, REPO, 123, "abc", "refs/heads/main", 500, "recovery", now=NOW)
        self.assertEqual(index["artifact"]["id"], 500)
        self.assertEqual(index["new"], 1)
        self.assertEqual(len(index["sha256"]), 9)
        write_json(self.directory / "briefing-input-index.json", index)
        self.assertTrue(recovery_index(self.directory, REPO, 123, "abc"))
        self.assertRaises(ValueError, recovery_index, self.directory, REPO, 124, "abc")
        index["delivery_mode"] = "manual"
        write_json(self.directory / "briefing-input-index.json", index)
        self.assertFalse(recovery_index(self.directory, REPO, 123, "abc"))

    def test_phase1c_review_workflow_uses_supported_nonproduction_artifact(self):
        import re
        workflow = Path(".github/workflows/phase-1c-review.yml").read_text()
        name = re.search(r"--artifact-name ([a-z0-9-]+)", workflow)[1]
        self.assertIn(f"name: {name}", workflow)
        self.assertNotEqual(name, "research-data")
        review = build_index(self.directory, REPO, 123, "abc", "refs/heads/main", 500,
                             "review", now=NOW, artifact_name=name)
        self.assertEqual(review["artifact"]["name"], "research-data-review")
        self.assertEqual(review["delivery_mode"], "review")

    def test_index_cannot_be_generated_for_corrupt_package(self):
        (self.directory / "briefing-draft.md").write_text("changed")
        with self.assertRaises(ValueError):
            build_index(self.directory, REPO, 123, "abc", "refs/heads/main", 500, "primary", now=NOW)
