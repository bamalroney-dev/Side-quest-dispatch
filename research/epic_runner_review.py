"""Read-only US Epic single-catalog collection and in-memory editorial rehearsal."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from . import epic_editorial as epic, gaming
from .editorial_handoff import prepare
from .http import HttpClient
from .verification import verify
from scripts.epic_offers import utc_date
from scripts.sync_epic_free_games import refresh


class ReviewClient:
    def __init__(self, client):
        self.client = client
        self.payload = None
        self.calls = 0

    def get(self, url, **kwargs):
        self.calls += 1
        if url != gaming.EPIC_URL or self.calls != 1:
            raise AssertionError("Expected one Epic US catalog request only")
        response = self.client.get(url, **kwargs)
        self.payload = json.loads(response.body)
        return response


def review(client, run_id, clock):
    client = ReviewClient(client)
    started = clock()
    records, health = gaming.collect_epic(client)
    health.update(new=len(records), previously_seen=0, coverage_diagnostics_version=1)
    snapshot = {"run_id": run_id, "collected_at": started.isoformat(),
                "previously_seen_urls": [], "articles": records}
    report = {"run_id": run_id, "snapshot_run_id": run_id, "sources": [health]}
    # Exercise the tracker against identical evidence, with no cache or extra requests.
    tracker = refresh(started, catalog_fetch=lambda: client.payload)
    verification = verify(snapshot, report, client, clock())
    now = clock()
    info = epic.coverage(health, records, verification, now)
    receipt, body = prepare(snapshot, report, verification, run_id, [], now)
    selected = set(receipt["included"])
    expected = {a["canonical_url"] for a in records if epic.eligibility(a, verification, now) == "verified"}
    observed = {a["canonical_url"] for a in records if a["canonical_url"] in body}
    listed = {o["claimUrl"]: utc_date(o["deadline"]) for o in tracker["offers"] + tracker["verifiedThisAttempt"]}
    collected = {a["canonical_url"]: utc_date(a["offer_window"]["ends_at"]) for a in records}
    if selected != expected or observed != expected or listed != collected:
        raise ValueError("Tracker, collection or editorial eligibility mismatch")
    if selected and prepare(snapshot, report, verification, run_id + 1, [receipt], now)[0]["included"]:
        raise ValueError("Repeat review produced duplicate selections")
    if client.calls != 1:
        raise AssertionError("Unexpected Epic request count")
    return {"checked_at": now.isoformat(), "run_id": run_id, "catalog_requests": client.calls,
            "source": gaming.EPIC_URL, "tracker": tracker["status"], "coverage": info,
            "editorial_urls": sorted(selected), "offers": tracker["offers"] + tracker["verifiedThisAttempt"]}


def main():
    report = review(HttpClient(max_attempts=1, timeout=10), int(os.environ["GITHUB_RUN_ID"]),
                    lambda: datetime.now(timezone.utc))
    report["commit"] = os.environ["GITHUB_SHA"]
    report["attempt"] = int(os.environ["GITHUB_RUN_ATTEMPT"])
    output = json.dumps(report, indent=2)
    Path("epic-runner-review.json").write_text(output + "\n", encoding="utf-8")
    print(output)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(epic.summary(report["coverage"]) + "\n")
    if report["coverage"]["status"] not in ("complete", "confirmed_empty"):
        print("::warning::Epic catalog coverage incomplete. Review the captured diagnostics.")


if __name__ == "__main__":
    main()
