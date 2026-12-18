"""Read-only delivery discovery and compact pointers to validated research packages."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from time import monotonic

from .contract import validate_document
from .execution import RECOVERY_SECONDS
from .handoff_gate import check_package
from .history import eligible, run_id
from .storage import write_json
from .validate import central_date

MAX_RUNS = 20
MAX_DOWNLOADS = 5

def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))

def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def build_index(directory, repo, number, commit, ref, artifact_id, mode, *, now=None,
                artifact_name="research-data"):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Invalid repository")
    number, artifact_id = run_id(number), run_id(artifact_id)
    manifest = check_package(directory, number, commit, ref, now=now)
    snapshot = read_json(directory / "latest.json")
    sources = [{key: source[key] for key in ("source", "status", "records", "new",
                "previously_seen", "duplicates_in_run")} for source in manifest["sources"]]
    files = dict(manifest["sha256"])
    for name in ("run-manifest.json", "validation-report.json"):
        files[name] = sha256(directory / name)
    return validate_document("briefing-input-index", {
        "schema_version": 1, "repository": repo, "github_run_id": number,
        "run_url": f"https://github.com/{repo}/actions/runs/{number}",
        "commit_sha": commit, "ref": ref, "delivery_mode": mode,
        "artifact": {"name": artifact_name, "id": artifact_id},
        "briefing_date": manifest["briefing_date"], "timezone": "America/Chicago",
        "collected_at": snapshot["collected_at"], "snapshot_run_id": snapshot["run_id"],
        "status": manifest["status"], "handoff_ready": True,
        "warnings": manifest.get("warnings", []), "sources": sources,
        "records": len(snapshot["articles"]), "new": sum(s["new"] for s in sources),
        "previously_seen": sum(s["previously_seen"] for s in sources),
        "required_inputs": ["latest.json", "source-health.json", "claim-verification.json",
                            "run-manifest.json", "validation-report.json"],
        "sha256": files,
        "notion_review_title": f"Side Quest Dispatch Research Review {number}",
    })

def probe(repo, day, *, now=None, runner=subprocess.run, clock=monotonic, seconds=120):
    """Find a valid same-day successful production package, not merely a green run."""
    now = now or datetime.now(timezone.utc)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Invalid repository")
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("Invalid Central date")
    started = clock()
    def gh(*args):
        remaining = seconds - (clock() - started)
        if remaining <= 0:
            raise TimeoutError("Delivery discovery budget exhausted")
        return runner(["gh", *args], check=True, timeout=min(30, remaining),
                      capture_output=True, text=True).stdout
    # Discovery errors are not proof of absence: propagate and fail closed.
    data = json.loads(gh("api", f"repos/{repo}/actions/workflows/research-collection.yml/runs?branch=main&status=success&per_page={MAX_RUNS}"))
    runs = data["workflow_runs"]
    if not isinstance(runs, list):
        raise ValueError("Invalid run listing")
    attempts = []
    for run in sorted(runs, key=lambda r: (r["created_at"], run_id(r["id"])), reverse=True):
        if not eligible(run, repo) or central_date(datetime.fromisoformat(run["created_at"])) != day:
            continue
        if len(attempts) >= MAX_DOWNLOADS:
            raise ValueError("Candidate limit reached without a valid package; absence is uncertain")
        number = run_id(run["id"])
        attempt = {"run_id": number, "status": "rejected"}
        attempts.append(attempt)
        # API outages and download transport errors are unknown, not absent. An
        # explicitly missing/expired artifact or invalid downloaded package is unusable.
        artifacts = json.loads(gh("api", f"repos/{repo}/actions/runs/{number}/artifacts?per_page=100"))["artifacts"]
        matches = [a for a in artifacts if a["name"] == "research-data" and not a["expired"]]
        if not matches:
            attempt["reason"] = "missing_or_expired_artifact"
            continue
        if len(matches) != 1:
            raise ValueError("Ambiguous research artifact")
        artifact_id = run_id(matches[0]["id"])
        with tempfile.TemporaryDirectory(prefix="delivery-probe-") as tmp:
            gh("run", "download", str(number), "--repo", repo, "--name", "research-data", "--dir", tmp)
            try:
                manifest = check_package(Path(tmp), number, run["head_sha"], "refs/heads/main", now=now)
                if manifest["briefing_date"] != day:
                    raise ValueError("Wrong Central date")
            except (ValueError, OSError, KeyError, TypeError) as exc:
                attempt["reason"] = str(exc)[:250]
                continue
        attempt["status"] = "valid"
        retry_sources = [s["source"] for s in manifest["sources"]
                         if s["status"] != "ok" and s["source"] in RECOVERY_SECONDS]
        return {"schema_version": 1, "briefing_date": day, "decision": "skip",
                "coverage_gaps": [s["source"] for s in manifest["sources"] if s["status"] != "ok"],
                "source_recovery_needed": retry_sources,
                "reason": ("Valid partial package; do not dispatch a second full collection. "
                           "Targeted in-collection recovery is bounded." if manifest["status"] == "partial"
                           else "Valid complete package"),
                "selected_run_id": number, "artifact_id": artifact_id,
                "status": manifest["status"], "warnings": manifest.get("warnings", []),
                "attempts": attempts}
    # If the bounded listing is full, absence may be outside the scan.
    if len(runs) >= MAX_RUNS and all(central_date(datetime.fromisoformat(r["created_at"])) >= day for r in runs):
        raise ValueError("Run listing limit reached; absence is uncertain")
    return {"schema_version": 1, "briefing_date": day, "decision": "collect",
            "selected_run_id": None, "artifact_id": None, "attempts": attempts}

def recovery_index(directory, repo, number, commit):
    """Only an explicitly requested recovery dispatch is eligible for auto-archive."""
    index = validate_document("briefing-input-index", read_json(directory / "briefing-input-index.json"))
    if (index["repository"], index["github_run_id"], index["commit_sha"], index["ref"],
            index["artifact"]["name"]) != (repo, run_id(number), commit, "refs/heads/main", "research-data"):
        raise ValueError("Delivery index producer identity mismatch")
    return index["delivery_mode"] == "recovery"

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    probe_parser = sub.add_parser("probe")
    probe_parser.add_argument("--date", default=central_date(datetime.now(timezone.utc)))
    probe_parser.add_argument("--output", type=Path, required=True)
    index_parser = sub.add_parser("index")
    index_parser.add_argument("--data-dir", type=Path, required=True)
    index_parser.add_argument("--output", type=Path, required=True)
    index_parser.add_argument("--artifact-id", required=True)
    index_parser.add_argument("--artifact-name", default="research-data")
    index_parser.add_argument("--mode", choices=("primary", "manual", "recovery", "review"), required=True)
    archive_parser = sub.add_parser("archive-check")
    archive_parser.add_argument("--index-dir", type=Path, required=True)
    archive_parser.add_argument("--run-id", required=True)
    archive_parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    repo = os.environ["GITHUB_REPOSITORY"]
    if args.operation == "probe":
        result = probe(repo, args.date)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        write_json(args.output, result)
        print(json.dumps(result, indent=2))
        if os.getenv("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
                out.write("collect=" + str(result["decision"] == "collect").lower() + "\n")
    elif args.operation == "index":
        result = build_index(args.data_dir, repo, os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_SHA"],
                             os.environ["GITHUB_REF"], args.artifact_id, args.mode, artifact_name=args.artifact_name)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        write_json(args.output, result)
        print(json.dumps(result, indent=2))
    else:
        allowed = recovery_index(args.index_dir, repo, args.run_id, args.commit)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write("archive=" + str(allowed).lower() + "\n")

if __name__ == "__main__":
    main()
