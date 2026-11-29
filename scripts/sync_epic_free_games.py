"""Publish a small US snapshot of Epic's active, free-to-claim base games."""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

EPIC_PROMOTIONS = (
    "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
    "?locale=en-US&country=US&allowCountries=US"
)
SNAPSHOT = Path("data/epic-free-games.json")


def utc_date(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def current_offers(payload, now):
    elements = payload["data"]["Catalog"]["searchStore"]["elements"]
    if not isinstance(elements, list):
        raise ValueError("Epic returned an unexpected catalog")
    offers = []
    for game in elements:
        price = (game.get("price") or {}).get("totalPrice") or {}
        if (
            game.get("offerType") != "BASE_GAME"
            or price.get("currencyCode") != "USD"
            or price.get("discountPrice") != 0
            or (price.get("originalPrice") or 0) <= 0
        ):
            continue

        title = game.get("title")
        mappings = game.get("offerMappings") or (game.get("catalogNs") or {}).get("mappings") or []
        slug = next((m.get("pageSlug") for m in mappings if m.get("pageType") == "productHome"), None)
        slug = slug or game.get("productSlug")
        if not title or not slug or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
            continue

        groups = (game.get("promotions") or {}).get("promotionalOffers") or []
        deadlines = set()
        for group in groups:
            for promo in group.get("promotionalOffers") or []:
                start = utc_date(promo.get("startDate"))
                end = utc_date(promo.get("endDate"))
                discount = promo.get("discountSetting") or {}
                if (
                    start and end and start <= now < end
                    and discount.get("discountType") == "PERCENTAGE"
                    and discount.get("discountPercentage") == 0
                ):
                    deadlines.add(end)
        if len(deadlines) == 1:
            offers.append({
                "title": title,
                "claimUrl": f"https://store.epicgames.com/en-US/p/{slug}",
                "deadline": next(iter(deadlines)).isoformat().replace("+00:00", "Z"),
                # A publicly priced storefront giveaway is claimable with a free Epic account.
                "subscriptionRequired": False,
            })
    return sorted(offers, key=lambda offer: (offer["title"], offer["claimUrl"], offer["deadline"]))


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
