"""Read-only external consumer for pending Phase 1D reviews. Never runs downloaded code."""
import argparse
import io
import json
import re
import subprocess
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .epic_handoff import consume, requested
from .http import HttpClient
from scripts.epic_offers import utc_date

REPO = "bamalroney-dev/Side-quest-dispatch"
BRANCH = "review/phase-1d-epic-verification"
WORKFLOW = ".github/workflows/epic-phase-1d-review.yml"


def get(path):
    return subprocess.run(["gh", "api", "--hostname", "github.com", f"repos/{REPO}/actions/{path}"],
                          check=True, stdout=subprocess.PIPE, timeout=30).stdout


def artifact(items, name, attempt, fetch):
    matches = [a for a in items if a["name"] == f"{name}-{attempt}" and not a["expired"]]
    if len(matches) != 1 or not 0 < matches[0]["size_in_bytes"] <= 131072:
        raise ValueError("Missing, ambiguous or oversized artifact")
    raw = fetch(f"artifacts/{int(matches[0]['id'])}/zip")
    if len(raw) > 131072:
        raise ValueError("Oversized archive")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if archive.namelist() != [name + ".json"] or archive.infolist()[0].file_size > 65536:
            raise ValueError("Unexpected review payload")
        return json.loads(archive.read(name + ".json"))


def poll(directory, client, clock, fetch=get):
    runs = json.loads(fetch(f"runs?branch={BRANCH}&per_page=30"))["workflow_runs"]
    run = next((r for r in runs if r["path"] == WORKFLOW and r["head_branch"] == BRANCH
                and (r.get("head_repository") or {}).get("full_name") == REPO
                and r["event"] in ("push", "workflow_dispatch")), None)
    if (not run or run["status"] != "completed" or run["conclusion"] != "success"
            or not timedelta(0) <= clock() - utc_date(run["updated_at"]) < timedelta(hours=1)):
        return
    rid, attempt, sha = int(run["id"]), int(run["run_attempt"]), run["head_sha"]
    if not re.fullmatch("[0-9a-f]{40}", sha) or min(rid, attempt) < 1:
        raise ValueError("Invalid run metadata")
    result = directory / f"epic-{rid}-{attempt}.json"
    if result.exists():
        return
    items = json.loads(fetch(f"runs/{rid}/artifacts"))["artifacts"]
    report = artifact(items, "epic-runner-review", attempt, fetch)
    if not requested(report):
        return
    pending = artifact(items, "epic-independent-review", attempt, fetch)
    if (pending["runner_id"], pending["attempt"], pending["commit"]) != (rid, attempt, sha):
        raise ValueError("Independent result provenance mismatch")
    if pending["status"] != "pending" or pending["draft"] is not None or pending["review_only"] is not True:
        return
    # Reserve before any Epic request, even across simultaneous or restarted workers.
    try:
        stream = result.open("x", encoding="utf-8")
    except FileExistsError:
        return
    with stream:
        try:
            outcome = consume(report, rid, attempt, sha, client, clock)
        except ValueError:
            outcome = {"status": "invalid_report", "draft": None}
        json.dump(outcome, stream, indent=2)
    return outcome["status"], result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    args.output_dir.mkdir(mode=0o700, exist_ok=True, parents=True)
    while True:
        try:
            item = poll(args.output_dir, HttpClient(timeout=10, max_attempts=1),
                        lambda: datetime.now(timezone.utc))
            if item:
                print(*item, flush=True)
        except (OSError, subprocess.SubprocessError, zipfile.BadZipFile, ValueError, KeyError,
                IndexError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
            print("Review unavailable:", type(exc).__name__, flush=True)
            if args.once:
                raise SystemExit(1)
        if args.once:
            return
        time.sleep(120)


if __name__ == "__main__":
    main()
