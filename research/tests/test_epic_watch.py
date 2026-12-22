import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from research.epic_watch import BRANCH, REPO, WORKFLOW, poll
from research.epic_runner_review import review
from research.http import FetchError
from test_collection import FixtureClient
from test_epic_runner_review import CATALOG, PRODUCT


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.fromisoformat("2026-12-18T20:31:10Z")
        patcher = patch("research.gaming.datetime")
        patcher.start().now.return_value = self.now
        self.addCleanup(patcher.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.client = FixtureClient(CATALOG, PRODUCT, CATALOG, PRODUCT)
        self.run = dict(id=101, run_attempt=2, head_sha="a"*40, path=WORKFLOW, head_branch=BRANCH,
                        event="push", head_repository={"full_name": REPO}, status="completed",
                        conclusion="success", updated_at=self.now.isoformat())
        self.report = review(FixtureClient(CATALOG, FetchError("HTTP 403", 1, 403)), 101, lambda: self.now)
        self.report.update(commit="a"*40, attempt=2)
        self.pending = dict(runner_id=101, attempt=2, commit="a"*40, status="pending", draft=None, review_only=True)

    def fetch(self, path):
        if path.startswith("runs?"):
            return json.dumps({"workflow_runs": [self.run]})
        names = ["epic-runner-review", "epic-independent-review"]
        if path == "runs/101/artifacts":
            return json.dumps({"artifacts": [dict(id=i, name=n+"-2", expired=False, size_in_bytes=1024)
                                             for i, n in enumerate(names, 1)]})
        i = ["artifacts/1/zip", "artifacts/2/zip"].index(path)
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.writestr(names[i]+".json", json.dumps([self.report, self.pending][i]))
        return data.getvalue()

    def poll(self):
        return poll(self.root, self.client, lambda: self.now, self.fetch)

    def test_pending_recovers_once(self):
        status, path = self.poll()
        self.assertEqual(status, "verified_for_review")
        self.assertIn("PlateUp", json.loads(path.read_text())["draft"])
        self.assertIsNone(self.poll())
        self.assertEqual(len(self.client.urls), 4)

    def test_ignores_success_or_fork(self):
        self.pending["status"] = "verified_for_review"
        self.assertIsNone(self.poll())
        self.pending["status"] = "pending"
        self.run["head_repository"]["full_name"] = "other/fork"
        self.assertIsNone(self.poll())
        self.assertFalse(self.client.urls)

    def test_mismatched_pending_commit_rejected(self):
        self.pending["commit"] = "b"*40
        with self.assertRaises(ValueError):
            self.poll()
        self.assertFalse(self.client.urls)
