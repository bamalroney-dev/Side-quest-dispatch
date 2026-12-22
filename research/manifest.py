"""Finalize collection diagnostics, including failed attempts."""
import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from jsonschema import ValidationError
from . import epic_editorial as epic
from .contract import validate_document
from .storage import write_json
from .validate import central_date, inspect

STAGES = ("history", "collection", "verification", "validation")
OUTCOMES = {"success", "failure", "cancelled", "skipped", "unknown"}

def build(directory, stages, now, *, expected_date=None, require_diagnostics=False):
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
    if require_diagnostics and not {"history-report.json", "execution-report.json"} <= set(validation.get("sha256", {})):
        errors.append("Required execution diagnostics missing")
    sources = health.get("sources", [])
    warnings = []
    for source in sources:
        if source["source"] == epic.EPIC and "catalog_validated" in source and not errors:
            snapshot = read("latest")
            verification = read("claim-verification")
            if snapshot and verification:
                articles = [a for a in snapshot["articles"] if a["source"] == epic.EPIC]
                info = epic.coverage(source, articles, verification, now)
                if info["status"] not in ("complete", "confirmed_empty"):
                    warnings.append(epic.summary(info))
        if source["status"] != "ok" and source.get("coverage_diagnostics_version") == 1:
            reasons = [str(c.get("error", "invalid records")) for c in source["checks"]
                       if c.get("status") == "failed" or c.get("skipped")]
            reasons.extend(str(i["reason"]) for i in source.get("coverage_issues", []))
            why = "; ".join(dict.fromkeys(reasons))[:500] or source.get("execution_error") or "Incomplete coverage"
            warnings.append(f"{source['source']} {source['status']}: {why}. "
                            "No-record result is not confirmation of no news/offers.")
    history = read("history-report") if (directory / "history-report.json").exists() else None
    if history:
        if history["status"] == "failed":
            errors.extend(history["errors"])
        if history["history_gap_possible"]:
            warnings.append("History may be incomplete: " + history["status"])
    ready = not errors
    status = ("partial" if warnings or any(s["status"] != "ok" for s in sources) else "complete") if ready else "failed"
    result = {
        "schema_version": 1, "briefing_date": expected_date,
        "timezone": "America/Chicago", "finished_at": now.isoformat(),
        "github_run_id": os.getenv("GITHUB_RUN_ID"), "commit_sha": os.getenv("GITHUB_SHA"),
        "ref": os.getenv("GITHUB_REF"), "snapshot_run_id": health.get("snapshot_run_id"),
        "status": status, "stages": stages, "handoff_ready": ready,
        "sources": sources, "errors": errors, "sha256": validation.get("sha256", {}), "warnings": warnings}
    if history:
        result["history"] = history
    return validate_document("run-manifest", result)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("research-data"))
    parser.add_argument("--expected-date", help="Intended Central date, set at collection start")
    parser.add_argument("--require-diagnostics", action="store_true")
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    stages = {key: os.getenv("STAGE_" + key.upper(), "unknown") for key in STAGES}
    manifest = build(args.data_dir, stages, datetime.now(timezone.utc), expected_date=args.expected_date, require_diagnostics=args.require_diagnostics)
    write_json(args.data_dir / "run-manifest.json", manifest)
    lines = ["# Research collection: " + manifest["status"], "",
             "Handoff ready: " + str(manifest["handoff_ready"]), ""]
    lines += [f"- {key}: {value}" for key, value in manifest["stages"].items()]
    lines += [f"- {s['source']}: {s['status']} ({s['new']} new)" for s in manifest["sources"]]
    for source in manifest["sources"]:
        if "duration_seconds" in source:
            lines.append(f"- {source['source']} elapsed: {source['duration_seconds']}s; "
                         f"attempted={source.get('attempted', True)}; "
                         f"execution error={source.get('execution_error', 'none')}")
    if "history" in manifest:
        history = manifest["history"]
        lines.append(f"- History: {history['status']} (run {history['selected_run_id']}; "
                     f"{len(history['attempts'])} candidate attempts; {history['duration_seconds']}s)")
    lines += ["- Warning: " + w for w in manifest["warnings"]]
    lines += ["- Error: " + e for e in manifest["errors"]]
    summary = "\n".join(lines) + "\n"
    (args.data_dir / "run-summary.md").write_text(summary, encoding="utf-8")
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(summary)
    return int(not manifest["handoff_ready"])

if __name__ == "__main__":
    raise SystemExit(main())
