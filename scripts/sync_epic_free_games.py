"""Publish a small US snapshot of Epic's active, free-to-claim base games."""
import json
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
    keys = ("title", "claimUrl", "deadline", "subscriptionRequired")
    return sorted(({k: offer[k] for k in keys} for offer in offers),
                  key=lambda offer: (offer["title"], offer["claimUrl"], offer["deadline"]))


def main():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    request = Request(EPIC_PROMOTIONS, headers={"Accept": "application/json"})
    with urlopen(request, timeout=20) as response:
        offers = current_offers(json.load(response), now)

    if SNAPSHOT.exists():
        previous = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        checked = utc_date(previous.get("checkedAt"))
        if previous.get("offers") == offers and checked and timedelta(0) <= now - checked < timedelta(hours=6):
            print(f"Epic checked: {len(offers)} offers, no snapshot update needed.")
            return

    checked = now.isoformat().replace("+00:00", "Z")
    SNAPSHOT.write_text(json.dumps({"checkedAt": checked, "offers": offers}, indent=2) + "\n", encoding="utf-8")
    print(f"Epic checked: wrote {len(offers)} active free offers.")


if __name__ == "__main__":
    main()
