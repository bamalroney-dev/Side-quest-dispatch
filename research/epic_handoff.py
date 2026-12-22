"""Consume one same-run Epic review request without updating production state."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .epic_fallback import check
from .http import FetchError, HttpClient


def requested(report):
    requests = report.get("fallback_requests")
    if (report.get("rotation_check") != "inconclusive" or not isinstance(requests, list)
            or len(requests) != 1 or not isinstance(requests[0], dict)):
        return False
    index = requests[0].get("event")
    events = report.get("requests")
    if type(index) is not int or not isinstance(events, list) or not 0 <= index < len(events):
        return False
    event = events[index]
    return (isinstance(event, dict) and event.get("endpoint") == "product"
            and event.get("phase") in ("collection", "verification")
            and event.get("result") == "failed" and event.get("http_status") == 403)


def consume(report, run_id, attempt, commit, client, clock):
    if (report.get("run_id"), report.get("attempt"), report.get("commit")) != (run_id, attempt, commit):
        raise ValueError("Report does not match this run, attempt and commit")
    if not requested(report):
        raise ValueError("No eligible product refusal")
    try:
        result = check(report, client, clock)
    except (FetchError, ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError):
        result = {"status": "pending", "runner_id": run_id, "draft": None}
    return {**result, "attempt": attempt, "commit": commit, "review_only": True,
            "rotation_check": report["rotation_check"]}


def main():
    with Path("handoff/epic-runner-review.json").open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Oversized review report")
    result = consume(json.loads(raw), int(os.environ["GITHUB_RUN_ID"]),
                     int(os.environ["GITHUB_RUN_ATTEMPT"]), os.environ["GITHUB_SHA"],
                     HttpClient(max_attempts=1, timeout=10), lambda: datetime.now(timezone.utc))
    Path("epic-independent-review.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    status = result["status"]
    print("Independent Epic check:", status)
    if status == "pending":
        print("::warning::Independent evidence incomplete. No draft created.")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(f"Independent Epic review **{status}**. Original rotation check remains inconclusive.\n")
        if status == "verified_for_review":
            summary.write("\nReview the independent artifact before the offer expires. No publishing action taken.\n")


if __name__ == "__main__":
    main()
