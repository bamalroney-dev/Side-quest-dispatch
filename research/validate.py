"""Validate a research package before it is eligible for editorial handoff."""
import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from jsonschema import ValidationError
from .briefing import markdown_link
from .contract import SOURCE_NAMES, validate_document
from .disney_food_blog import SOURCE as DFB
from .gaming import POKEMON, EPIC, LUNA
from .storage import write_json
from .verification import briefing_candidates

FILES = ("latest.json", "source-health.json", "claim-verification.json",
         "history.sqlite3", "briefing-draft.md")
CENTRAL = ZoneInfo("America/Chicago")

def central_date(value):
    if value.tzinfo is None:
        raise ValueError("Timestamp must include an offset")
    return value.astimezone(CENTRAL).date().isoformat()

def inspect(directory, expected_date=None, *, now=None):
    now = now or datetime.now(timezone.utc)
    expected_date = expected_date or central_date(now)
    if date.fromisoformat(expected_date).isoformat() != expected_date:
        raise ValueError("Expected date must be YYYY-MM-DD")
    errors, hashes, documents = [], {}, {}
    for name in FILES:
        try:
            payload = (directory / name).read_bytes()
            hashes[name] = hashlib.sha256(payload).hexdigest()
            if name.endswith(".json"):
                documents[name] = validate_document(name[:-5], json.loads(payload))
            elif name.endswith(".md"):
                documents[name] = payload.decode("utf-8")
        except (OSError, ValueError, ValidationError) as exc:
            errors.append(f"{name}: {getattr(exc, 'message', str(exc))}")
    # Optional for legacy packages; mandatory for new handoff packages.
    for name in ("history-report.json", "execution-report.json"):
        path = directory / name
        if path.exists():
            try:
                payload = path.read_bytes()
                hashes[name] = hashlib.sha256(payload).hexdigest()
                documents[name] = validate_document(name[:-5], json.loads(payload))
            except (OSError, ValueError, ValidationError) as exc:
                errors.append(f"{name}: {getattr(exc, 'message', str(exc))}")
    snapshot = documents.get("latest.json", {})
    report = documents.get("source-health.json", {})
    verification = documents.get("claim-verification.json", {})
    if snapshot and report and verification:
        try:
            candidates = briefing_candidates(snapshot, report)
            if snapshot["collected_at"] != report["collected_at"]:
                errors.append("Health timestamp mismatch")
            if (snapshot["run_id"], snapshot["collected_at"]) != (verification["run_id"], verification["collected_at"]):
                errors.append("Verification identity mismatch")
            collected = datetime.fromisoformat(snapshot["collected_at"])
            checked = datetime.fromisoformat(verification["checked_at"])
            if central_date(collected) != expected_date:
                errors.append("Collection date mismatch")
            if checked < collected or checked > now or collected > now:
                errors.append("Invalid verification chronology")
            urls = [a["canonical_url"] for a in snapshot["articles"]]
            seen = set(snapshot["previously_seen_urls"])
            if len(urls) != len(set(urls)) or not seen <= set(urls):
                errors.append("Duplicate or unknown canonical URLs")
            sources = report["sources"]
            if len(sources) != len(SOURCE_NAMES) or {s["source"] for s in sources} != SOURCE_NAMES:
                errors.append("Expected exact five configured sources")
            if any(a["source"] not in SOURCE_NAMES for a in snapshot["articles"]):
                errors.append("Unknown article source")
            for source in sources:
                records = [a for a in snapshot["articles"] if a["source"] == source["source"]]
                new = sum(a["canonical_url"] not in seen for a in records)
                if (len(records), new, len(records)-new) != (
                    source["records"], source["new"], source["previously_seen"]):
                    errors.append("Coverage mismatch: " + source["source"])
                if source["status"] == "failed" and records:
                    errors.append("Failed source returned records: " + source["source"])
            execution = documents.get("execution-report.json")
            if execution:
                started = datetime.fromisoformat(execution["started_at"])
                ended = datetime.fromisoformat(execution["finished_at"])
                if not started <= collected <= ended <= now or not execution["usable"]:
                    errors.append("Execution chronology or usability mismatch")
                by_source = {item["source"]: item for item in execution["sources"]}
                if set(by_source) != SOURCE_NAMES:
                    errors.append("Execution source coverage mismatch")
                for source in sources:
                    item = by_source.get(source["source"])
                    if not item or any(item[key] != source.get(key) for key in ("status", "attempted", "duration_seconds", "execution_error")) or item["records"] != source["records"] + source["duplicates_in_run"]:
                        errors.append("Execution diagnostics mismatch: " + source["source"])
            if all(s["status"] == "failed" for s in sources):
                errors.append("All sources failed")
            expected_claims = {}
            for name, fields in ((POKEMON, {"release_date", "msrp"}), (EPIC, {"current_price", "claim_deadline"}),
                                 (LUNA, {"current_price", "claim_deadline"})):
                for article in candidates.get(name, []):
                    expected_claims[article["canonical_url"]] = fields
            findings = verification["articles"]
            if set(findings) != set(expected_claims):
                errors.append("Verification coverage mismatch")
            for url, finding in findings.items():
                claims = finding["claims"]
                if set(claims) != expected_claims.get(url, set()):
                    errors.append("Claim fields mismatch: " + url)
                for field, claim in claims.items():
                    if claim["status"] != "verified":
                        continue
                    value = claim["value"]
                    if field == "release_date":
                        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                            errors.append("Invalid release date")
                    elif field == "claim_deadline":
                        deadline = datetime.fromisoformat(value)
                        central_date(deadline)
                        if deadline <= now and (" until " + value + ".") in documents.get("briefing-draft.md", ""):
                            errors.append("Expired offer in briefing draft")
                    elif field == "current_price":
                        if not isinstance(value, dict) or value.get("currency") != "USD" or value.get("market") != "US" or type(value.get("amount_cents")) is not int or value["amount_cents"] < 0:
                            errors.append("Invalid verified US price")
            rendered = documents.get("briefing-draft.md", "")
            if not rendered.strip() or f"Collected at {snapshot['collected_at']} · Collection run {snapshot['run_id']}" not in rendered:
                errors.append("Missing or mismatched briefing draft")
            for article in candidates.get(DFB, []):
                title = " ".join(article["title"].split())
                if markdown_link(title, article["canonical_url"]) not in rendered:
                    errors.append("DFB draft missing: " + article["canonical_url"])
        except (ValueError, KeyError, TypeError, AttributeError, ValidationError) as exc:
            errors.append(f"Invalid research documents: {getattr(exc, 'message', str(exc))}")
    try:
        with closing(sqlite3.connect((directory / "history.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA foreign_key_check").fetchone():
                errors.append("SQLite foreign key check failed")
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                errors.append("SQLite integrity check failed")
            row = db.execute("SELECT snapshot, health FROM runs ORDER BY id DESC LIMIT 1").fetchone()
            if not row or json.loads(row[0] or "null") != snapshot or json.loads(row[1]) != report:
                errors.append("Database/export mismatch")
    except (sqlite3.Error, ValueError, OSError) as exc:
        errors.append(f"Invalid history: {exc}")
    return validate_document("validation-report", {
        "schema_version": 1, "valid": not errors, "errors": errors, "sha256": hashes,
        "snapshot_run_id": snapshot.get("run_id"), "collected_at": snapshot.get("collected_at"),
        "expected_date": expected_date})

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("research-data"))
    parser.add_argument("--expected-date", help="Explicit Central date for historical offline validation")
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    result = inspect(args.data_dir, args.expected_date)
    write_json(args.data_dir / "validation-report.json", result)
    print(json.dumps(result, indent=2))
    return int(not result["valid"])

if __name__ == "__main__":
    raise SystemExit(main())
