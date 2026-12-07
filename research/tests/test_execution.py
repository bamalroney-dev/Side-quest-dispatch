import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from research.execution import collect_all, run_source
from research.disney_food_blog import SOURCE
from research.storage import record_run
from test_collection import NOW

def healthy(source):
    return [], {"source": source, "status": "ok", "method": None, "checks": []}

class ExecutionTests(unittest.TestCase):
    def test_worker_exception_does_not_stop_other_sources(self):
        calls = []
        def run(source, seconds):
            calls.append(source)
            if source == "one":
                raise RuntimeError("bad source")
            return healthy(source)
        batches = collect_all(sources=["one", "two"], run=run)
        self.assertEqual(calls, ["one", "two"])
        self.assertEqual(batches[0][1]["execution_error"], "collector_exception")
        self.assertEqual(batches[1][1]["status"], "ok")

    def test_hard_worker_timeout_is_classified(self):
        def runner(args, **kwargs):
            self.assertEqual(kwargs["timeout"], 0.5)
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        _, health = run_source(SOURCE, 0.5, runner=runner)
        self.assertEqual(health["execution_error"], "source_timeout")
        self.assertTrue(health["attempted"])

    def test_nonzero_worker_exit(self):
        _, health = run_source(SOURCE, 1, runner=lambda *a, **k: subprocess.CompletedProcess([], 1))
        self.assertEqual(health["execution_error"], "collector_exit")

    def test_worker_output_validation(self):
        def runner(args, **kwargs):
            Path(args[-1]).write_text(json.dumps(healthy(SOURCE)), encoding="utf-8")
            return subprocess.CompletedProcess(args, 0)
        _, health = run_source(SOURCE, 1, runner=runner)
        self.assertEqual(health["status"], "ok")
        self.assertTrue(health["attempted"])
        self.assertGreaterEqual(health["duration_seconds"], 0)

    def test_bad_worker_output_is_rejected(self):
        def runner(args, **kwargs):
            Path(args[-1]).write_text(json.dumps(healthy("different")), encoding="utf-8")
            return subprocess.CompletedProcess(args, 0)
        _, health = run_source(SOURCE, 1, runner=runner)
        self.assertEqual(health["execution_error"], "invalid_collector_result")

    def test_total_budget_caps_source_and_marks_unattempted(self):
        ticks = iter([0, 0, 4, 6])
        budgets = []
        def run(source, seconds):
            budgets.append(seconds)
            return healthy(source)
        batches = collect_all(sources=["a", "b", "c"], run=run, clock=lambda: next(ticks),
                              source_seconds=3, total_seconds=5)
        self.assertEqual(budgets, [3, 1])
        self.assertFalse(batches[-1][1]["attempted"])
        self.assertEqual(batches[-1][1]["execution_error"], "collection_budget_exhausted")

    def test_total_failure_retains_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            record_run(directory, NOW, [healthy(SOURCE)])
            original = (directory / "latest.json").read_bytes()
            batches = collect_all(sources=[SOURCE], run=lambda *a: (_ for _ in ()).throw(RuntimeError()))
            self.assertFalse(record_run(directory, NOW, batches))
            self.assertEqual((directory / "latest.json").read_bytes(), original)

    def test_real_subprocess_timeout(self):
        # Exercise the real subprocess timeout machinery, without contacting the web.
        def runner(args, **kwargs):
            import sys
            return subprocess.run([sys.executable, "-c", "import time; time.sleep(10)"], **kwargs)
        _, health = run_source(SOURCE, 0.1, runner=runner)
        self.assertEqual(health["execution_error"], "source_timeout")

    def test_verbose_is_forwarded_to_worker(self):
        def runner(args, **kwargs):
            self.assertIn("--verbose", args)
            Path(args[-1]).write_text(json.dumps(healthy(SOURCE)), encoding="utf-8")
            return subprocess.CompletedProcess(args, 0)
        self.assertEqual(run_source(SOURCE, 1, runner=runner, verbose=True)[1]["status"], "ok")
