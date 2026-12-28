"""Publish a small US snapshot of Epic's active, free-to-claim base games."""
import argparse
import json
import os
import re
from http.client import HTTPException
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

try:
    from .epic_offers import EPIC_URL as EPIC_PROMOTIONS, active_offers, catalog_entries
except ImportError:  # direct script invocation
    from epic_offers import EPIC_URL as EPIC_PROMOTIONS, active_offers, catalog_entries

SNAPSHOT = Path("data/epic-free-games.json")


def utc_date(value):
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) and value.endswith("Z") else None
    except ValueError:
        return None


def current_offers(payload, now):
    offers, issues = active_offers(payload, now)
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


def has_post_rotation_checkpoint(previous, now):
    """A saved v2 complete (including confirmed-empty) check covers this rotation."""
    if not isinstance(previous, dict) or previous.get("schemaVersion") != 2:
        return False
    rotation = now.astimezone(timezone.utc).replace(hour=16, minute=0, second=0, microsecond=0)
    if now < rotation:
        rotation -= timedelta(days=1)
    try:
        saved = checkpoint(previous, now)
        if saved is None or not rotation <= utc_date(saved["checkedAt"]) <= now:
            return False
        # A later degraded attempt must not be mistaken for a successful check.
        # Its valid lastComplete still counts if it was saved after this rotation.
        return previous.get("checkedAt") == saved["checkedAt"] == previous.get("lastSuccessfulCheck")
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def pending(issue):
    return {"title": issue["title"], "reason": "ambiguous_offer"}


def refresh(now, previous=None, *, catalog_fetch=fetch_catalog):
    saved = checkpoint(previous, now)
    stamp = now.isoformat().replace("+00:00", "Z")
    count, verified, unresolved, error = None, [], [], None
    try:
        payload = catalog_fetch()
        count = catalog_entries(payload)
        offers, issues = active_offers(payload, now)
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fallback-if-needed", action="store_true",
                        help="Skip the catalog request if a validated checkpoint already covers the latest 16:00 UTC rotation")
    args = parser.parse_args()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    previous = json.loads(SNAPSHOT.read_text(encoding="utf-8")) if SNAPSHOT.exists() else None
    if args.fallback_if_needed and has_post_rotation_checkpoint(previous, now):
        message = "Epic fallback skipped: saved complete checkpoint covers the latest 16:00 UTC rotation"
        print(message)
        if os.getenv("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as report:
                print(message, file=report)
        return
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
