import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from research.history import restore, validate_history
from research.storage import record_run
from research.disney_food_blog import SOURCE
from test_collection import NOW

REPO = "bamalroney-dev/Side-quest-dispatch"
def run(number, **extra):
    return {"id": number, "path": ".github/workflows/research-collection.yml",
            "head_branch": "main", "status": "completed", "conclusion": "success",
            "event": "schedule", "head_repository": {"full_name": REPO}, **extra}

class HistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.dest = self.root / "dest"
        record_run(self.source, NOW, [([], {"source": SOURCE, "status": "ok", "checks": []})])
        self.calls = []

    def runner(self, runs, bad=(), corrupt=()):
        def invoke(args, **kwargs):
            self.calls.append(args)
            if args[1] == "api":
                result = {"workflow_runs": runs} if "/workflows/" in args[-1] else runs[0]
                return subprocess.CompletedProcess(args, 0, stdout=json.dumps(result))
            number = int(args[3])
            if number in bad:
                raise subprocess.CalledProcessError(1, args)
            path = Path(args[-1]) / "history.sqlite3"
            if number in corrupt:
                path.write_bytes(b"not a database")
            else:
                shutil.copyfile(self.source / "history.sqlite3", path)
            return subprocess.CompletedProcess(args, 0, stdout="")
        return invoke

    def test_restores_latest_and_preserves_database_bytes(self):
        result = restore(self.dest, REPO, runner=self.runner([run(10), run(9)]))
        self.assertEqual(result["status"], "restored")
        self.assertEqual(result["selected_run_id"], 10)
        self.assertEqual((self.dest / "history.sqlite3").read_bytes(), (self.source / "history.sqlite3").read_bytes())

    def test_missing_and_corrupt_artifacts_recover_with_gap_warning(self):
        result = restore(self.dest, REPO, runner=self.runner([run(10), run(9), run(8)], bad=[10], corrupt=[9]))
        self.assertEqual(result["status"], "recovered")
        self.assertEqual(result["selected_run_id"], 8)
        self.assertTrue(result["history_gap_possible"])
        self.assertEqual(len(result["attempts"]), 3)

    def test_no_implicit_reset_and_five_attempt_limit(self):
        result = restore(self.dest, REPO, runner=self.runner([run(n) for n in range(10, 3, -1)], bad=range(4,11)))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(result["attempts"]), 5)
        self.assertFalse((self.dest / "history.sqlite3").exists())

    def test_explicit_new_baseline(self):
        result = restore(self.dest, REPO, new_history=True, runner=self.runner([]))
        self.assertEqual(result["status"], "new_baseline")
        self.assertEqual(self.calls, [])
        self.assertTrue(result["history_gap_possible"])

    def test_existing_history_never_overwritten(self):
        original = (self.source / "history.sqlite3").read_bytes()
        result = restore(self.source, REPO, explicit_id=10, runner=self.runner([run(10)]))
        self.assertEqual(result["status"], "failed")
        self.assertEqual((self.source / "history.sqlite3").read_bytes(), original)

    def test_existing_valid_history_can_be_reused(self):
        result = restore(self.source, REPO, runner=self.runner([]))
        self.assertEqual(result["status"], "local")
        self.assertEqual(self.calls, [])

    def test_wrong_branch_rejected(self):
        result = restore(self.dest, REPO, explicit_id=10, runner=self.runner([run(10, head_branch="feature")]))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(self.calls), 1)

    def test_explicit_run_does_not_fall_back(self):
        result = restore(self.dest, REPO, explicit_id=10, runner=self.runner([run(10), run(9)], bad=[10]))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(result["attempts"]), 1)

    def test_time_budget_stops_recovery(self):
        ticks = iter([0, 0, 130, 130, 130])
        result = restore(self.dest, REPO, runner=self.runner([run(10), run(9)]), clock=lambda: next(ticks), seconds=120)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(self.calls), 1)
        self.assertFalse((self.dest / "history.sqlite3").exists())

    def test_history_validation_rejects_expired_deadline(self):
        with self.assertRaises(TimeoutError):
            validate_history(self.source / "history.sqlite3", deadline=1, clock=lambda: 2)
