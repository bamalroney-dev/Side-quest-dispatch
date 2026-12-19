"""Publish a small US snapshot of Epic's active, free-to-claim base games."""
import json
import os
import re
from http.client import HTTPException
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from types import SimpleNamespace

try:
    from .epic_offers import EPIC_URL as EPIC_PROMOTIONS, active_offers
except ImportError:  # direct script invocation
    from epic_offers import EPIC_URL as EPIC_PROMOTIONS, active_offers

SNAPSHOT = Path("data/epic-free-games.json")


def utc_date(value):
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) and value.endswith("Z") else None
    except ValueError:
        return None


def fetch_product(url):
    with urlopen(Request(url, headers={"Accept": "text/html", "User-Agent": "SideQuestDispatch/1.0"}), timeout=20) as response:
        body = response.read(4_000_001)
        if len(body) > 4_000_000:
            raise ValueError("Product response exceeds byte limit")
        return SimpleNamespace(body=body, url=response.geturl())


def current_offers(payload, now, *, product_fetch=fetch_product):
    offers, issues = active_offers(payload, now, fetch_product=product_fetch)
    if issues:
        # Never replace a valid saved offer list with an uncertain empty/partial result.
        raise ValueError("Epic coverage degraded; snapshot unchanged: " + json.dumps(issues))
    return public_offers(offers)


def public_offers(offers):
    keys = ("title", "claimUrl", "deadline", "subscriptionRequired")
    return sorted(({k: offer[k] for k in keys} for offer in offers),
                  key=lambda offer: (offer["title"], offer["claimUrl"], offer["deadline"]))


def fetch_catalog():
    request = Request(EPIC_PROMOTIONS, headers={"Accept": "application/json"})
    with urlopen(request, timeout=20) as response:
        body = response.read(4_000_001)
        if len(body) > 4_000_000:
            raise ValueError("Oversized catalog")
        return json.loads(body)


def catalog_entries(payload):
    """Do not interpret a missing or structurally invalid window as no giveaway."""
    store = payload["data"]["Catalog"]["searchStore"]
    entries = store["elements"]
    if not isinstance(entries, list) or payload.get("errors"):
        raise ValueError("Invalid catalog")
    if not entries and "paging" not in store:
        raise ValueError("Empty catalog lacks a total")
    if "paging" in store:
        total = store["paging"]["total"]
        if type(total) is not int or total != len(entries):
            raise ValueError("Incomplete catalog")
    for item in entries:
        if not isinstance(item["offerType"], str) or not item["offerType"].strip():
            raise ValueError("Missing type")
        promotions = item["promotions"]
        if promotions is None:
            continue
        groups = promotions["promotionalOffers"]
        if not isinstance(groups, list):
            raise ValueError("Invalid promotions")
        for group in groups:
            if not isinstance(group["promotionalOffers"], list):
                raise ValueError("Invalid windows")
            for window in group["promotionalOffers"]:
                start, end = utc_date(window["startDate"]), utc_date(window["endDate"])
                discount = window["discountSetting"]
                if (not start or not end or start >= end
                        or discount["discountType"] != "PERCENTAGE"
                        or type(discount["discountPercentage"]) is not int
                        or not 0 <= discount["discountPercentage"] <= 100):
                    raise ValueError("Invalid promotion")
    return len(entries)


def checkpoint(previous, now):
    if previous is None:
        return None
    if not isinstance(previous, dict):
        raise ValueError("Invalid prior snapshot")
    if previous.get("schemaVersion", 1) == 1:
        # Legacy empty arrays may have been produced by the old BASE_GAME filter.
        saved = {"checkedAt": previous["checkedAt"], "offers": previous["offers"]}
        if saved["offers"] == []:
            return None
    elif previous["schemaVersion"] == 2:
        saved = previous["lastComplete"]
        if saved is None:
            return None
    else:
        raise ValueError("Unsupported snapshot version")
    checked = utc_date(saved["checkedAt"])
    if not checked or checked > now or not isinstance(saved["offers"], list):
        raise ValueError("Invalid checkpoint")
    for offer in saved["offers"]:
        if (not utc_date(offer["deadline"]) or not isinstance(offer["title"], str)
                or not offer["title"].strip()
                or not re.fullmatch(r"https://store\.epicgames\.com/en-US/p/[a-z0-9-]+", offer["claimUrl"])
                or type(offer["subscriptionRequired"]) not in (bool, type(None))):
            raise ValueError("Invalid saved offer")
    return saved


def pending(issue):
    # Never publish arbitrary exception text, request headers, or URLs.
    reason = issue["reason"]
    if "403" in reason:
        code = "product_access_denied"
    elif "Product verification" in reason:
        code = "product_unverified"
    else:
        code = "ambiguous_offer"
    return {"title": issue["title"], "reason": code}


def refresh(now, previous=None, *, catalog_fetch=fetch_catalog, product_fetch=fetch_product):
    saved = checkpoint(previous, now)
    stamp = now.isoformat().replace("+00:00", "Z")
    count, verified, unresolved, error = None, [], [], None
    try:
        payload = catalog_fetch()
        count = catalog_entries(payload)
        offers, issues = active_offers(payload, now, fetch_product=product_fetch)
        verified = public_offers(offers)
        unresolved = [pending(issue) for issue in issues]
    except HTTPError as exc:
        error = f"catalog_http_{exc.code}"
    except (OSError, HTTPException):
        error = "catalog_unavailable"
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        error = "invalid_catalog"

    if error:
        status = "unavailable"
    elif unresolved:
        status = "partial"
    else:
        status = "complete" if verified else "confirmed_empty"
        saved = {"checkedAt": stamp, "offers": verified}

    # Existing clients use checkedAt as the verification time for the entire list.
    # Keep partial discoveries separate until clients support per-offer evidence.
    checked = saved["checkedAt"] if saved else None
    visible = []
    if saved and timedelta(0) <= now - utc_date(checked) < timedelta(hours=30):
        visible = [o for o in saved["offers"] if utc_date(o["deadline"]) > now]
    return {"schemaVersion": 2, "status": status, "lastAttemptAt": stamp,
            "checkedAt": checked, "lastSuccessfulCheck": checked, "offers": visible,
            "lastComplete": saved, "pendingVerification": unresolved,
            "verifiedThisAttempt": verified if status == "partial" else [],
            "diagnostics": {"catalogEntries": count, "verified": len(verified),
                            "pending": len(unresolved), "error": error,
                            "cached": len(visible) if error or unresolved else 0}}


def save(path, snapshot):
    stream = NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            json.dump(snapshot, stream, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def main():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    previous = json.loads(SNAPSHOT.read_text(encoding="utf-8")) if SNAPSHOT.exists() else None
    snapshot = refresh(now, previous)
    save(SNAPSHOT, snapshot)
    diag = snapshot["diagnostics"]
    warning = snapshot["status"] in {"partial", "unavailable"}
    message = (f"Epic coverage {snapshot['status']} | verified {diag['verified']} | "
               f"pending {diag['pending']} | cached {diag['cached']} | "
               f"error {diag['error'] or 'none'} | last complete {snapshot['checkedAt'] or 'never'}")
    print(("::warning::" if warning else "") + message)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as report:
            print(message, file=report)


if __name__ == "__main__":
    main()
