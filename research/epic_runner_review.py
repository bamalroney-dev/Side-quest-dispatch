"""Read-only US Epic collection, recheck and in-memory editorial rehearsal."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import epic_editorial as epic, gaming
from .editorial_handoff import prepare
from .epic_fallback import identity
from .epic_handoff import requested
from .http import FetchError, HttpClient
from .verification import verify
from scripts.epic_offers import utc_date
from scripts.sync_epic_free_games import refresh


class ReviewClient:
    def __init__(self, client):
        self.client = client
        self.blocked = set()
        self.responses = {}
        self.events = []
        self.refusals = []
        self.catalog = None
        self.phase = "collection"

    def get(self, url, **kwargs):
        host = urlsplit(url).hostname
        kind = "catalog" if url == gaming.EPIC_URL else "product"
        event = {"phase": self.phase, "endpoint": kind}
        self.events.append(event)
        if host in self.blocked:
            event["result"] = "skipped_after_refusal"
            raise FetchError("Host refused access earlier in review", 0)
        try:
            response = self.client.get(url, **kwargs)
        except FetchError as exc:
            event.update(result="failed", http_status=exc.status)
            if exc.status == 403 and kind == "product":
                self.refusals.append((len(self.events) - 1, self.catalog, url))
            if exc.status in (401, 403, 429):
                self.blocked.add(host)
            raise
        event["result"] = "received"
        if kind == "catalog":
            self.catalog = response.body
        if self.phase == "collection":
            self.responses[url] = response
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
    tracker = refresh(started, catalog_fetch=lambda: json.loads(client.responses[gaming.EPIC_URL].body),
                      product_fetch=client.responses.__getitem__)
    client.phase = "verification"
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
    # Only a new active window with successful verification exercises rotation.
    baseline_end = utc_date("2026-12-19T16:00:00Z")
    rotated = any(utc_date(a["offer_window"]["starts_at"]) >= baseline_end
                  and a["canonical_url"] in selected for a in records)
    passed = rotated and info["status"] == "complete" and tracker["status"] == "complete"
    fallback = []
    for index, catalog, url in client.refusals:
        try:
            offer = identity(catalog, url, now)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            continue
        fallback.append({"event": index, "offer": offer})
    return {"fallback_requests": fallback, "checked_at": now.isoformat(), "run_id": run_id, "requests": client.events,
            "tracker": tracker["status"], "coverage": info, "post_fixture_rotation": rotated,
            "editorial_urls": sorted(selected), "rotation_check": "passed" if passed else "inconclusive"}


def main():
    report = review(HttpClient(max_attempts=1, timeout=10), int(os.environ["GITHUB_RUN_ID"]),
                    lambda: datetime.now(timezone.utc))
    report["commit"] = os.environ["GITHUB_SHA"]
    report["attempt"] = int(os.environ["GITHUB_RUN_ATTEMPT"])
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as outputs:
        outputs.write(f"fallback={str(requested(report)).lower()}\n")
    output = json.dumps(report, indent=2)
    Path("epic-runner-review.json").write_text(output + "\n", encoding="utf-8")
    print(output)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(f"Epic US rotation check **{report['rotation_check']}**\n\n"
                      + epic.summary(report["coverage"]) + "\n")
        if requested(report):
            summary.write("\nAn independent check will run after the report uploads.\n")
    if report["rotation_check"] != "passed":
        print("::warning::Live rotation unconfirmed. Review endpoint outcomes before rollout.")


if __name__ == "__main__":
    main()
