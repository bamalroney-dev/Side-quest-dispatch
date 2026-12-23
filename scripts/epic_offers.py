"""US promotions API rules shared by research and the free-games tracker."""
import re
from datetime import datetime, timedelta

EPIC_STORE = "store.epicgames.com"
EPIC_URL = ("https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
            "?locale=en-US&country=US&allowCountries=US")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]*")


def utc_date(value):
    if not isinstance(value, str):
        raise ValueError("Missing promotion date")
    result = datetime.fromisoformat(value)
    if result.utcoffset() != timedelta(0):
        raise ValueError("Expected UTC date")
    return result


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


def product_slug(item):
    for mapping in (item.get("offerMappings") or []) + ((item.get("catalogNs") or {}).get("mappings") or []):
        slug = mapping.get("pageSlug") or ""
        if mapping.get("pageType") in {"productHome", "edition"} and SLUG.fullmatch(slug):
            return slug
    slug = (item.get("productSlug") or "").removesuffix("/home")
    if not SLUG.fullmatch(slug):
        raise ValueError("No public storefront slug")
    return slug


def active_offers(payload, now):
    """Return verified eligible offers and explicit unresolved-offer diagnostics."""
    try:
        store = payload["data"]["Catalog"]["searchStore"]
        elements = store["elements"]
    except (KeyError, TypeError) as exc:
        raise ValueError("Unexpected Epic storefront response") from exc
    if not isinstance(elements, list) or payload.get("errors"):
        raise ValueError("Unexpected Epic storefront offers")
    if "paging" in store and store["paging"].get("total") != len(elements):
        raise ValueError("Epic promotion listing incomplete")
    offers, issues = [], []
    duplicates = set()
    seen = set()
    for item in elements:
        try:
            if not isinstance(item, dict) or "offerType" not in item or "promotions" not in item:
                raise ValueError("Malformed promotion entry")
            price = (item.get("price") or {}).get("totalPrice") or {}
            kind = item.get("offerType")
            if kind in {"ADD_ON", "DLC", "DEMO", "CONSUMABLE", "TRIAL", "FREE_WEEKEND"}:
                continue
            windows = set()
            for group in (item.get("promotions") or {}).get("promotionalOffers") or []:
                for promo in group["promotionalOffers"]:
                    discount = promo.get("discountSetting") or {}
                    if discount.get("discountType") != "PERCENTAGE" or discount.get("discountPercentage") != 0:
                        continue
                    start, end = utc_date(promo["startDate"]), utc_date(promo["endDate"])
                    if start <= now < end:
                        windows.add((start, end))
            if not windows:
                continue
            if len(windows) != 1:
                raise ValueError("Conflicting active promotion windows")
            start, end = next(iter(windows))
            if not price.get("currencyCode") or type(price.get("discountPrice")) is not int:
                raise ValueError("Missing active promotion pricing")
            if price["currencyCode"] != "USD" or price["discountPrice"] != 0:
                continue
            original = price.get("originalPrice")
            paths = {c["path"].lower() for c in item.get("categories", [])}
            categories = {part for path in paths for part in path.split("/")}
            if categories & {"addons", "add-ons", "dlc", "demos", "trials", "consumables", "freeweekend"}:
                continue
            title = item["title"]
            if not isinstance(title, str) or not title.strip():
                raise ValueError("Missing promotion title")
            if re.search(r"\b(?:free weekend|free trial|demo|add-on|dlc)\b", title, re.I):
                continue
            if re.match(r"mystery game\b", title.strip(), re.I):
                raise ValueError("Unrevealed promotion")
            if type(original) is not int or original < 0:
                raise ValueError("Invalid original price")
            vault = (kind in {"BASE_GAME", "OTHERS"}
                     and {"games", "freegames", "freegames/vaulted"} <= paths)
            if not vault:
                if kind != "BASE_GAME" or item.get("isCodeRedemptionOnly"):
                    raise ValueError("Unclear game eligibility")
                if original == 0:
                    continue
            claim = f"https://{EPIC_STORE}/en-US/p/{product_slug(item)}"
            if claim in seen:
                duplicates.add(claim)
                raise ValueError("Duplicate active promotion identity")
            seen.add(claim)
            offers.append({"title": title, "claimUrl": claim, "deadline": end.isoformat().replace("+00:00", "Z"),
                           "subscriptionRequired": None, "price_cents": price["discountPrice"], "currency": price["currencyCode"],
                           "window": {"starts_at": start.isoformat(), "ends_at": end.isoformat(), "market": "US"},
                           "evidence_url": EPIC_URL})
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            issues.append({"title": str(item.get("title", ""))[:200] if isinstance(item, dict) else "",
                           "reason": str(exc)[:250]})
    return [o for o in offers if o["claimUrl"] not in duplicates], issues
