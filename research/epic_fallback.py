"""Independent, review-only confirmation of an Epic runner's refused product."""
import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from scripts.epic_offers import EPIC_STORE, EPIC_URL, product_slug, utc_date
from . import gaming, epic_editorial
from .briefing import claim_lines, markdown_link
from .http import FetchError, HttpClient
from .verification import verify


def identity(body, product_url, now):
    """Bind to one active US offer, even when a future item shares the slug."""
    payload = gaming.epic_catalog(body)
    matches = []
    for item in payload["data"]["Catalog"]["searchStore"]["elements"]:
        try:
            slug = product_slug(item)
        except ValueError:
            continue
        if product_url != f"https://{EPIC_STORE}/p/{slug}?lang=en-US":
            continue
        for group in (item["promotions"] or {}).get("promotionalOffers", []):
            for window in group["promotionalOffers"]:
                start, end = utc_date(window["startDate"]), utc_date(window["endDate"])
                if start <= now < end and window["discountSetting"]["discountPercentage"] == 0:
                    matches.append((item, start, end))
    if len(matches) != 1:
        raise ValueError("Expected a single active promotion")
    item, start, end = matches[0]
    if any(not isinstance(item.get(k), str) or not item[k].strip() or len(item[k]) > 300
           for k in ("id", "namespace", "title", "offerType")):
        raise ValueError("Missing offer identity")
    return {"market": "US", "offer_id": item["id"], "namespace": item["namespace"],
            "title": item["title"], "type": item["offerType"], "product_url": product_url,
            "starts_at": start.isoformat(), "ends_at": end.isoformat()}


class BoundClient:
    """Never fetch a URL from the report. Only accept the live parser's exact match."""
    def __init__(self, client, target, clock):
        self.client, self.target, self.clock = client, target, clock
        self.catalogs = self.products = 0

    def get(self, url, **kwargs):
        if url == EPIC_URL:
            response = self.client.get(url, **kwargs)
            if response.url != EPIC_URL or identity(response.body, self.target["product_url"], self.clock()) != self.target:
                raise ValueError("Promotion changed since runner observation")
            self.catalogs += 1
            return response
        if url != self.target["product_url"] or self.catalogs != self.products + 1:
            raise ValueError("Outside the requested product check")
        self.products += 1
        return self.client.get(url, **kwargs)


def check(report, client, clock):
    requests = report["fallback_requests"]
    if len(requests) != 1 or report["rotation_check"] != "inconclusive":
        raise ValueError("Expected one unresolved product")
    request = requests[0]
    event = report["requests"][request["event"]]
    if (event.get("http_status") != 403 or event["endpoint"] != "product"
            or event["result"] != "failed" or event["phase"] not in ("collection", "verification")):
        raise ValueError("Missing product refusal")
    target = request["offer"]
    started = clock()
    checked = utc_date(report["checked_at"])
    end = utc_date(target["ends_at"])
    if not (utc_date(target["starts_at"]) <= checked <= started < min(end, checked + timedelta(hours=1))):
        raise ValueError("Request expired or outside promotion window")
    bound = BoundClient(client, target, clock)
    records, health = gaming.collect_epic(bound)
    url = f"https://{EPIC_STORE}/en-US" + urlsplit(target["product_url"]).path
    records = [a for a in records if a["canonical_url"] == url]
    if len(records) != 1 or bound.products != 1:
        raise ValueError("Independent collection did not verify the requested product")
    run_id = report["run_id"]
    if type(run_id) is not int or run_id <= 0:
        raise ValueError("Invalid run ID")
    snapshot = {"run_id": run_id, "collected_at": started.isoformat(),
                "previously_seen_urls": [], "articles": records}
    health.update(new=1, previously_seen=0, coverage_diagnostics_version=1)
    sources = {"run_id": run_id, "snapshot_run_id": run_id, "sources": [health]}
    verification = verify(snapshot, sources, bound, clock())
    now = clock()
    if (bound.products != 2 or bound.catalogs != 2 or not started <= now < checked + timedelta(hours=1)
            or epic_editorial.eligibility(records[0], verification, now) != "verified"):
        raise ValueError("Independent recheck failed or evidence expired")
    finding = verification["articles"][url]
    preview = ["## Epic Games Store", "", "Independent review of one offer. Catalog coverage remains unconfirmed.",
               f"Checked at {now.isoformat()} for runner {run_id}.", "",
               "- " + markdown_link(finding["subject"], url), "  " + epic_editorial.claim_note(finding)]
    preview.extend("  " + line for line in claim_lines(finding, now))
    return {"status": "verified_for_review", "runner_id": run_id, "checked_at": now.isoformat(),
            "offer": target, "claim_url": url, "evidence": finding,
            "draft": "\n".join(preview)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    try:
        with args.report.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError("Oversized report")
        result = check(json.loads(raw), HttpClient(max_attempts=1, timeout=10),
                       lambda: datetime.now(timezone.utc))
    except (OSError, FetchError, KeyError, ValueError, TypeError, AttributeError, IndexError,
            OverflowError, RecursionError):
        print(json.dumps({"status": "pending", "draft": None}))
        raise SystemExit(1)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
