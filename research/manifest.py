"""Finalize collection diagnostics, including failed attempts."""
import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from jsonschema import ValidationError
from .contract import validate_document
from .storage import write_json
from .validate import central_date, inspect

STAGES = ("history", "collection", "verification", "validation")
OUTCOMES = {"success", "failure", "cancelled", "skipped", "unknown"}

def build(directory, stages, now, *, expected_date=None):
    expected_date = expected_date or central_date(now)
    errors = []
    def read(name):
        try:
            return validate_document(name, json.loads((directory / (name + ".json")).read_text(encoding="utf-8")))
        except (OSError, ValueError, ValidationError) as exc:
            errors.append(f"{name}: {getattr(exc, 'message', str(exc))}")
            return {}
    validation = read("validation-report")
    health = read("source-health")
    stages = {key: stages.get(key) if stages.get(key) in OUTCOMES else "unknown" for key in STAGES}
    if stages["history"] not in ("success", "skipped"):
        errors.append("History stage did not complete")
    for key in STAGES[1:]:
        if stages[key] != "success":
            errors.append(f"{key} stage: {stages[key]}")
    if validation:
        if not validation["valid"]:
            errors.extend(validation["errors"])
        else:
            # Recompute against the actual bytes and the original intended Central date.
            current = inspect(directory, expected_date, now=now)
            if current != validation:
                errors.append("Validation report does not match current package")
                errors.extend(current["errors"])
    sources = health.get("sources", [])
    ready = not errors
    status = ("partial" if any(s["status"] != "ok" for s in sources) else "complete") if ready else "failed"
    return validate_document("run-manifest", {
        "schema_version": 1, "briefing_date": expected_date,
        "timezone": "America/Chicago", "finished_at": now.isoformat(),
        "github_run_id": os.getenv("GITHUB_RUN_ID"), "commit_sha": os.getenv("GITHUB_SHA"),
        "ref": os.getenv("GITHUB_REF"), "snapshot_run_id": health.get("snapshot_run_id"),
        "status": status, "stages": stages, "handoff_ready": ready,
        "sources": sources, "errors": errors, "sha256": validation.get("sha256", {})})

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("research-data"))
    parser.add_argument("--expected-date", help="Intended Central date, set at collection start")
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    stages = {key: os.getenv("STAGE_" + key.upper(), "unknown") for key in STAGES}
    manifest = build(args.data_dir, stages, datetime.now(timezone.utc), expected_date=args.expected_date)
    write_json(args.data_dir / "run-manifest.json", manifest)
    lines = ["# Research collection: " + manifest["status"], "",
             "Handoff ready: " + str(manifest["handoff_ready"]), ""]
    lines += [f"- {key}: {value}" for key, value in manifest["stages"].items()]
    lines += [f"- {s['source']}: {s['status']} ({s['new']} new)" for s in manifest["sources"]]
    lines += ["- Error: " + e for e in manifest["errors"]]
    summary = "\n".join(lines) + "\n"
    (args.data_dir / "run-summary.md").write_text(summary, encoding="utf-8")
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(summary)
    return int(not manifest["handoff_ready"])

if __name__ == "__main__":
    raise SystemExit(main())
