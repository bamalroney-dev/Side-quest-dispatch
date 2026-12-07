"""Verify collection artifacts before editorial side effects."""
import base64
import json
from datetime import datetime, timezone

from jsonschema import ValidationError
from .contract import validate_document
from .manifest import build, STAGES
from .validate import inspect

MARKER = "RELIABILITY_CONTRACT_V1"
WORKFLOW = ".github/workflows/research-collection.yml"

def producer_requires_manifest(repo, source, command):
    result = command("gh", "api", f"repos/{repo}/contents/{WORKFLOW}?ref={source['head_sha']}")
    document = json.loads(result.stdout)
    return MARKER in base64.b64decode(document["content"]).decode("utf-8")

def check_package(directory, run_id, commit_sha, ref, *, now=None, require=True):
    now = now or datetime.now(timezone.utc)
    try:
        path = directory / "run-manifest.json"
        if not path.exists() and not require:
            return None
        manifest = validate_document("run-manifest", json.loads(path.read_text(encoding="utf-8")))
        if (manifest["github_run_id"], manifest["commit_sha"], manifest["ref"]) != (str(run_id), commit_sha, ref):
            raise ValueError("Manifest producer identity mismatch")
        if manifest["handoff_ready"] is not True or manifest["status"] not in ("complete", "partial"):
            raise ValueError("Manifest blocks handoff")
        if any(manifest["stages"].get(stage) != "success" for stage in STAGES):
            raise ValueError("Required collection stage did not succeed")
        finished = datetime.fromisoformat(manifest["finished_at"])
        if finished.tzinfo is None or finished > now:
            raise ValueError("Invalid manifest completion time")
        # Validate the immutable draft at finalization; the existing editorial
        # renderer independently removes offers expired at the time of review.
        report = validate_document("validation-report", json.loads((directory / "validation-report.json").read_text(encoding="utf-8")))
        actual = inspect(directory, manifest["briefing_date"], now=finished)
        if not actual["valid"] or actual != report or actual["sha256"] != manifest["sha256"]:
            raise ValueError("Artifact validation or checksum mismatch")
        if not {"history-report.json", "execution-report.json"} <= set(actual["sha256"]):
            raise ValueError("Required execution diagnostics missing")
        rebuilt = build(directory, manifest["stages"], finished, expected_date=manifest["briefing_date"], require_diagnostics=True)
        for key in ("status", "handoff_ready", "snapshot_run_id", "sources", "history", "warnings", "errors", "sha256"):
            if rebuilt.get(key) != manifest.get(key):
                raise ValueError("Manifest state mismatch: " + key)
        if not rebuilt.get("history"):
            raise ValueError("History report missing")
        return manifest
    except (OSError, KeyError, TypeError, ValidationError) as exc:
        raise ValueError(f"Invalid handoff package: {getattr(exc, 'message', str(exc))}") from exc
