"""Restore collection history from bounded, provenance-checked GitHub artifacts."""
import argparse
import json
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path
from time import monotonic

from .execution import positive_seconds
from .storage import write_json
from .contract import validate_document
from jsonschema import ValidationError

LOG = logging.getLogger(__name__)
WORKFLOW = ".github/workflows/research-collection.yml"
MAX_CANDIDATES = 5

def run_id(value):
    if not re.fullmatch(r"[1-9][0-9]{0,19}", str(value)):
        raise ValueError("Invalid GitHub Actions run ID")
    return int(value)

def validate_history(path, *, deadline=None, clock=monotonic):
    if not path.is_file() or path.is_symlink():
        raise ValueError("History database missing or not a regular file")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        if deadline is not None:
            db.set_progress_handler(lambda: int(clock() >= deadline), 1000)
            if clock() >= deadline:
                raise TimeoutError("History validation budget exhausted")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Broken SQLite foreign keys")
        # Check compatibility with storage.record_run before accepting the file.
        db.execute("SELECT canonical_url, record, first_run_id, last_run_id FROM articles LIMIT 1").fetchone()
        row = db.execute("SELECT id, snapshot, health FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            raise ValueError("History contains no collection runs")
        health = json.loads(row[2])
        if health["run_id"] != row[0] or not isinstance(health["sources"], list):
            raise ValueError("Invalid history metadata")
        if row[1] is not None and json.loads(row[1])["run_id"] != row[0]:
            raise ValueError("Invalid history snapshot identity")
        if deadline is not None and clock() >= deadline:
            raise TimeoutError("History validation budget exhausted")
        return row[0]

def eligible(run, repo, *, history=False):
    return (run.get("path") == WORKFLOW and run.get("head_branch") == "main"
            and run.get("status") == "completed" and run.get("conclusion") in ({"success", "failure"} if history else {"success"})
            and run.get("event") in {"schedule", "workflow_dispatch"}
            and (run.get("head_repository") or {}).get("full_name", "").lower() == repo.lower())

def validate_checkpoint(directory, *, deadline, clock):
    """Accept committed history even if verification or editorial readiness failed."""
    number = validate_history(directory / "history.sqlite3", deadline=deadline, clock=clock)
    health = validate_document("source-health", json.loads((directory / "source-health.json").read_text(encoding="utf-8")))
    latest = validate_document("latest", json.loads((directory / "latest.json").read_text(encoding="utf-8")))
    with closing(sqlite3.connect((directory / "history.sqlite3").resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.set_progress_handler(lambda: int(clock() >= deadline), 1000)
        row = db.execute("SELECT health FROM runs WHERE id=?", (number,)).fetchone()
        current = db.execute("SELECT snapshot FROM runs WHERE snapshot IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
        expected = json.loads(current[0]) if current else {
            "schema_version": 1, "run_id": None, "collected_at": None,
            "articles": [], "previously_seen_urls": []}
        if json.loads(row[0]) != health or latest != expected:
            raise ValueError("History checkpoint exports do not match database")
    inherited_gap = False
    if (directory / "history-report.json").exists():
        prior = validate_document("history-report", json.loads((directory / "history-report.json").read_text(encoding="utf-8")))
        if prior["status"] == "failed":
            raise ValueError("Checkpoint did not restore history")
        inherited_gap = prior["history_gap_possible"]
    if clock() >= deadline:
        raise TimeoutError("History checkpoint budget exhausted")
    return number, inherited_gap

def restore(directory, repo, *, explicit_id=None, new_history=False, seconds=120,
            runner=subprocess.run, clock=monotonic):
    """Never replace an existing DB. Return diagnostics on all controlled failures."""
    seconds = positive_seconds(seconds)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / "history.sqlite3"
    start = clock()
    report = {"schema_version": 1, "status": "failed", "selected_run_id": None,
              "snapshot_run_id": None, "history_gap_possible": False, "attempts": [], "errors": []}
    def gh(*args):
        remaining = seconds - (clock()-start)
        if remaining <= 0:
            raise TimeoutError("History recovery budget exhausted")
        return runner(["gh", *args], check=True, timeout=min(30, remaining),
                      capture_output=True, text=True).stdout
    def finish():
        report["duration_seconds"] = round(clock()-start, 3)
        write_json(directory / "history-report.json", report)
        return report
    try:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            raise ValueError("Invalid repository name")
        if explicit_id is not None and new_history:
            raise ValueError("Choose either explicit history or a new baseline")
        if destination.exists() or destination.is_symlink():
            if new_history or explicit_id is not None:
                raise ValueError("Refusing to replace existing history")
            report.update(status="local", snapshot_run_id=validate_history(destination, deadline=start+seconds, clock=clock))
            return finish()
        if new_history:
            report.update(status="new_baseline", history_gap_possible=True)
            return finish()
        if explicit_id is not None:
            number = run_id(explicit_id)
            runs = [json.loads(gh("api", f"repos/{repo}/actions/runs/{number}"))]
            if runs[0].get("id") != number:
                raise ValueError("Explicit run ID mismatch")
        else:
            runs = json.loads(gh("api", f"repos/{repo}/actions/workflows/research-collection.yml/runs?branch=main&status=completed&per_page={MAX_CANDIDATES}"))["workflow_runs"]
        # GitHub returns newest first; explicitly sort by creation date, then run ID.
        runs = sorted(runs, key=lambda item: (item.get("created_at", ""), run_id(item["id"])), reverse=True)[:MAX_CANDIDATES]
        if not runs:
            raise ValueError("No prior completed history; explicit new baseline required")
        for run in runs:
            number = run_id(run["id"])
            attempt = {"run_id": number, "status": "failed"}
            report["attempts"].append(attempt)
            try:
                if not eligible(run, repo, history=True):
                    raise ValueError("History run failed provenance checks")
                with tempfile.TemporaryDirectory(prefix=".history-", dir=directory) as tmp:
                    gh("run", "download", str(number), "--repo", repo, "--name", "research-data", "--dir", tmp)
                    source = Path(tmp) / "history.sqlite3"
                    snapshot_id, inherited_gap = validate_checkpoint(Path(tmp), deadline=start+seconds, clock=clock)
                    # Hard link publishes the validated file atomically and refuses overwrite.
                    os.link(source, destination)
                attempt["status"] = "ok"
                recovered = len(report["attempts"]) > 1
                report.update(status="recovered" if recovered else "restored", selected_run_id=number,
                              snapshot_run_id=snapshot_id, history_gap_possible=recovered or inherited_gap or explicit_id is not None)
                return finish()
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError, ValidationError) as exc:
                attempt["error"] = type(exc).__name__
                LOG.warning("History run %s rejected: %s", number, type(exc).__name__)
                if destination.exists() or clock()-start >= seconds:
                    break
        report["errors"].append("No eligible valid history artifact restored; collection blocked")
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError, ValidationError) as exc:
        report["errors"].append(f"History restoration failed: {type(exc).__name__}")
        LOG.warning("History restoration failed: %s", type(exc).__name__)
    return finish()

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("research-data"))
    parser.add_argument("--repo", default=os.getenv("GITHUB_REPOSITORY", "bamalroney-dev/Side-quest-dispatch"))
    parser.add_argument("--run-id")
    parser.add_argument("--new-history", action="store_true")
    parser.add_argument("--seconds", type=positive_seconds, default=120)
    args = parser.parse_args()
    report = restore(args.data_dir, args.repo, explicit_id=args.run_id,
                     new_history=args.new_history, seconds=args.seconds)
    print(json.dumps(report, indent=2))
    return int(report["status"] == "failed")

if __name__ == "__main__":
    raise SystemExit(main())
