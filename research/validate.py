"""Validate a current research package and emit a machine-readable report."""
import argparse
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from .storage import write_json
from .verification import briefing_candidates

FILES = ("latest.json", "source-health.json", "claim-verification.json",
         "history.sqlite3", "briefing-draft.md")

def inspect(directory, expected_date=None):
    errors = []
    hashes = {}
    snapshot = report = {}
    for name in FILES:
        try:
            hashes[name] = hashlib.sha256((directory / name).read_bytes()).hexdigest()
        except OSError as exc:
            errors.append(f"{name}: {exc}")
    try:
        snapshot, report, verification = [
            json.loads((directory / name).read_text(encoding="utf-8"))
            for name in FILES[:3]]
        briefing_candidates(snapshot, report)
        identity = (snapshot["run_id"], snapshot["collected_at"])
        if identity != (verification["run_id"], verification["collected_at"]):
            errors.append("Verification identity mismatch")
        if snapshot["collected_at"] != report["collected_at"]:
            errors.append("Health timestamp mismatch")
        date = datetime.fromisoformat(snapshot["collected_at"]).astimezone(
            ZoneInfo("America/Chicago")).date().isoformat()
        if expected_date and date != expected_date:
            errors.append("Collection date mismatch")
        urls = [a["canonical_url"] for a in snapshot["articles"]]
        if len(urls) != len(set(urls)):
            errors.append("Duplicate canonical URLs")
        if len({s["source"] for s in report["sources"]}) != 5 or len(report["sources"]) != 5:
            errors.append("Expected five distinct sources")
        seen = set(snapshot["previously_seen_urls"])
        for source in report["sources"]:
            records = [a for a in snapshot["articles"] if a["source"] == source["source"]]
            if len(records) != source["new"] + source["previously_seen"]:
                errors.append("Coverage mismatch: " + source["source"])
            if sum(a["canonical_url"] not in seen for a in records) != source["new"]:
                errors.append("New record mismatch: " + source["source"])
        for url, finding in verification["articles"].items():
            if url not in urls:
                errors.append("Unknown verification URL")
            for claim in finding["claims"].values():
                if claim["status"] == "verified" and (
                    "value" not in claim or not claim.get("evidence_url")):
                    errors.append("Verified claim lacks evidence")
        if all(s["status"] == "failed" for s in report["sources"]):
            errors.append("All sources failed")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        errors.append(f"Invalid research documents: {exc}")
    try:
        with sqlite3.connect((directory / "history.sqlite3").resolve().as_uri() + "?mode=ro", uri=True) as db:
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                errors.append("SQLite integrity check failed")
            row = db.execute("SELECT snapshot, health FROM runs ORDER BY id DESC LIMIT 1").fetchone()
            if not row or json.loads(row[0] or "null") != snapshot or json.loads(row[1]) != report:
                errors.append("Database/export mismatch")
    except (sqlite3.Error, ValueError, OSError) as exc:
        errors.append(f"Invalid history: {exc}")
    return {"schema_version": 1, "valid": not errors, "errors": errors,
            "sha256": hashes, "snapshot_run_id": snapshot.get("run_id"),
            "collected_at": snapshot.get("collected_at")}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("research-data"))
    parser.add_argument("--expected-date")
    args = parser.parse_args()
    result = inspect(args.data_dir, args.expected_date)
    write_json(args.data_dir / "validation-report.json", result)
    print(json.dumps(result, indent=2))
    return int(not result["valid"])

if __name__ == "__main__":
    raise SystemExit(main())
