"""Derive Epic editorial eligibility from the current package, never the web cache."""
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from scripts.editorial import timestamp
from .gaming import EPIC, EPIC_URL

CENTRAL = ZoneInfo("America/Chicago")


def eligibility(article, verification, now):
    """Recheck paired evidence at review time, including the proposed edition date."""
    url = article["canonical_url"]
    finding = (verification or {}).get("articles", {}).get(url, {})
    window = article.get("offer_window") or {}
    claims = finding.get("claims", {})
    price = claims.get("current_price", {})
    deadline = claims.get("claim_deadline", {})
    try:
        start, end = timestamp(window["starts_at"]), timestamp(window["ends_at"])
        if end <= now:
            return "expired"
        if start > now or window["market"] != "US":
            return "pending"
        checked = timestamp(verification["checked_at"])
        if not timedelta(0) <= now - checked < timedelta(hours=30):
            return "stale"
        if price["status"] != "verified" or deadline["status"] != "verified":
            return "pending"
        amount = price["value"]
        if (amount.get("currency") != "USD" or amount.get("market") != "US"
                or type(amount.get("amount_cents")) is not int or amount["amount_cents"] != 0
                or timestamp(deadline["value"]) != end):
            return "pending"
        match = re.fullmatch(r"https://store\.epicgames\.com/en-US/p/([a-z0-9-]+)", url)
        if not match or finding.get("subject") != article["title"] or price["evidence_url"] != deadline["evidence_url"]:
            return "pending"
        if price["evidence_url"] not in (EPIC_URL, f"https://store.epicgames.com/p/{match[1]}?lang=en-US"):
            return "pending"
    except (KeyError, TypeError, AttributeError, ValueError):
        return "pending"
    return "verified"


def coverage(source, articles, verification, now):
    states = [eligibility(a, verification, now) for a in articles]
    issues = source.get("coverage_issues", [])
    reasons = [issue.get("reason", "") for issue in issues]
    reasons.extend((verification or {}).get("articles", {}).get(a["canonical_url"], {})
                   .get("claims", {}).get("current_price", {}).get("reason", "") for a in articles)
    denied = any(re.search(r"\b403\b", reason) for reason in reasons) or any(
        check.get("http_status") == 403 for check in source.get("checks", []))
    pending = len(issues) + states.count("pending")
    verified = states.count("verified")
    if source["status"] == "failed":
        status = "unavailable"
    elif pending or source["status"] == "degraded":
        status = "partial"
    elif "stale" in states:
        status = "stale"
    elif verified:
        status = "complete"
    elif states:
        status = "expired"
    elif source.get("coverage") == "no_active_eligible_offers" and source.get("catalog_validated"):
        status = "confirmed_empty"
        if not verification or not timedelta(0) <= now - timestamp(verification["collected_at"]) < timedelta(hours=30):
            status = "stale"
    else:
        status = "unknown"
    return {"status": status, "http_403": denied, "verified": verified, "pending": pending,
            "expired": states.count("expired"), "stale": states.count("stale")}


def summary(info):
    count = f"{info['verified']} verified, {info['pending']} pending, {info['expired']} expired, {info['stale']} stale."
    if info["status"] == "confirmed_empty":
        return "No active eligible offers found in the official US promotions response."
    if info["status"] == "complete":
        return "Epic US coverage complete. " + count
    if info["http_403"]:
        count += " Epic returned HTTP 403."
    return f"Epic US coverage {info['status']}. {count} Availability is unconfirmed for withheld offers."


def claim_note(finding):
    deadline = timestamp(finding["claims"]["claim_deadline"]["value"]).astimezone(CENTRAL)
    terms = ("No subscription required." if finding["claims"]["current_price"]["evidence_url"] == EPIC_URL
             else "Subscription requirement unconfirmed. Check Epic before claiming.")
    return f"Claim by {deadline:%b %d, %Y at %I:%M %p %Z}. {terms}"
