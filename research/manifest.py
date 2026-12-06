"""Finalize collection diagnostics even when an earlier workflow stage failed."""
import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from .storage import write_json

def build(directory, stages, now):
    def read(name):
        try:
            return json.loads((directory / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    validation = read("validation-report.json")
    health = read("source-health.json")
    sources = health.get("sources", [])
    ready = validation.get("valid") is True and all(
        stages.get(key) == "success" for key in ("collection", "verification", "validation"))
    status = ("partial" if any(s["status"] != "healthy" for s in sources)
              else "complete") if ready else "failed"
    return {"schema_version": 1, "briefing_date": now.astimezone(ZoneInfo("America/Chicago")).date().isoformat(),
            "timezone": "America/Chicago", "finished_at": now.isoformat(),
            "github_run_id": os.getenv("GITHUB_RUN_ID"), "commit_sha": os.getenv("GITHUB_SHA"),
            "ref": os.getenv("GITHUB_REF"), "snapshot_run_id": health.get("snapshot_run_id"),
            "status": status, "stages": stages, "handoff_ready": ready,
            "sources": sources, "errors": validation.get("errors", []),
            "sha256": validation.get("sha256", {})}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("research-data"))
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    stages = {key: os.getenv("STAGE_" + key.upper(), "unknown")
              for key in ("history", "collection", "verification", "validation")}
    manifest = build(args.data_dir, stages, datetime.now(timezone.utc))
    write_json(args.data_dir / "run-manifest.json", manifest)
    lines = ["# Research collection: " + manifest["status"], "",
             "Handoff ready: " + str(manifest["handoff_ready"]), ""]
    lines += [f"- {key}: {value}" for key, value in stages.items()]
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
