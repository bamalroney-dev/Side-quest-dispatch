"""Conservative US promotion parser shared by research and the public tracker.

A vault listing is discovery only, not proof of a claimable full game.
"""
import json
import re
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlsplit

EPIC_STORE = "store.epicgames.com"
EPIC_URL = ("https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
            "?locale=en-US&country=US&allowCountries=US")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]*")
MAX_PRODUCT_CHECKS = 4


def utc_date(value):
    if not isinstance(value, str):
        raise ValueError("Missing promotion date")
    result = datetime.fromisoformat(value)
    if result.utcoffset() != timedelta(0):
        raise ValueError("Expected UTC date")
    return result


def product_slug(item):
    for mapping in (item.get("offerMappings") or []) + ((item.get("catalogNs") or {}).get("mappings") or []):
        slug = mapping.get("pageSlug") or ""
        if mapping.get("pageType") in {"productHome", "edition"} and SLUG.fullmatch(slug):
            return slug
    slug = (item.get("productSlug") or "").removesuffix("/home")
    if not SLUG.fullmatch(slug):
        raise ValueError("No public storefront slug")
    return slug


class ProductEvidence(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_json = False
        self.parts = []
        self.products = []
        self.free_labels = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self.parts = []
            self.in_json = True
        label = attrs.get("aria-label") or ""
        if attrs.get("role") == "group":
            match = re.fullmatch(r"Free, was \$([0-9][0-9,]*\.\d{2}), -100%\. Sale ends .+\.", label)
            if match and float(match[1].replace(",", "")) > 0:
                self.free_labels.append(label)

    def handle_data(self, data):
        if self.in_json:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.in_json:
            self.in_json = False
            try:
                item = json.loads("".join(self.parts))
                if isinstance(item, dict) and item.get("@type") == "Product":
                    self.products.append(item)
            except ValueError:
                pass


def confirm_product(response, slug, title, end, *, edition):
    """Require agreement between exact PDP identity, US JSON-LD and promo deadline."""
    parts = urlsplit(response.url)
    if (parts.scheme, parts.hostname, parts.path) not in {
            ("https", EPIC_STORE, f"/p/{slug}"), ("https", EPIC_STORE, f"/en-US/p/{slug}")}:
        raise ValueError("Store redirected away from the exact offer")
    parser = ProductEvidence()
    parser.feed(response.body.decode("utf-8", errors="replace"))
    parser.close()
    for product in parser.products:
        offer = product.get("offers") or {}
        if (product.get("url") != f"https://{EPIC_STORE}/p/{slug}"
                or str(product.get("name", "")).casefold() != title.casefold()
                or offer.get("category") != "VideoGame"
                or offer.get("availability") != "https://schema.org/InStock"
                or offer.get("priceCurrency") != "USD"
                or type(offer.get("price")) not in (int, float) or offer["price"] != 0):
            continue
        if edition and not re.search(r"\bincludes (?:the )?base game\b", product.get("description", ""), re.I):
            continue
        # Site JSON-LD may express inclusive end as 1ms later. Keep the API's earlier deadline.
        if abs(utc_date(offer.get("priceValidUntil")) - end) > timedelta(seconds=1):
            continue
        # Require a matching former paid price and deadline in visible accessible price data.
        for label in parser.free_labels:
            date = label.split("Sale ends ", 1)[1].rstrip(".")
            try:
                displayed = datetime.strptime(date, "%m/%d/%Y at %I:%M %p UTC").replace(tzinfo=end.tzinfo)
            except ValueError:
                continue
            if displayed == end:
                return
    raise ValueError("Exact product page did not corroborate a paid full-game giveaway")


def active_offers(payload, now, *, fetch_product=None):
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
    product_checks = 0
    seen = set()
    for item in elements:
        try:
            if not isinstance(item, dict) or "offerType" not in item or "promotions" not in item:
                raise ValueError("Malformed promotion entry")
            price = (item.get("price") or {}).get("totalPrice") or {}
            kind = item.get("offerType")
            if kind in {"ADD_ON", "DLC", "DEMO", "CONSUMABLE"}:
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
            vaulted = any(c.get("path") == "freegames/vaulted" for c in item.get("categories", []))
            if kind == "BASE_GAME" and original == 0 and not item.get("isCodeRedemptionOnly") and not vaulted:
                # Permanently free games are not temporary paid-game giveaways.
                continue
            if kind == "BASE_GAME" and type(original) is int and original > 0 and not item.get("isCodeRedemptionOnly"):
                needs_product = False
            elif kind in {"OTHERS", "EDITION", "BUNDLE", "BASE_GAME"}:
                needs_product = True
            else:
                raise ValueError("Unrecognized active free promotion type")
            title, slug = item["title"], product_slug(item)
            if not isinstance(title, str) or not title.strip():
                raise ValueError("Missing promotion title")
            claim = f"https://{EPIC_STORE}/en-US/p/{slug}"
            if needs_product:
                if product_checks >= MAX_PRODUCT_CHECKS or fetch_product is None:
                    raise ValueError("Active promotion requires exact store-page verification")
                product_checks += 1
                try:
                    confirm_product(fetch_product(f"https://{EPIC_STORE}/p/{slug}?lang=en-US"),
                                    slug, title, end, edition=kind != "BASE_GAME")
                except Exception as exc:
                    raise ValueError(f"Product verification unavailable: {type(exc).__name__}: {str(exc)[:160]}") from exc
            if claim in seen:
                raise ValueError("Duplicate active promotion identity")
            seen.add(claim)
            offers.append({"title": title, "claimUrl": claim, "deadline": end.isoformat().replace("+00:00", "Z"),
                           "subscriptionRequired": False,
                           "window": {"starts_at": start.isoformat(), "ends_at": end.isoformat(), "market": "US"},
                           "evidence_url": f"https://{EPIC_STORE}/p/{slug}?lang=en-US" if needs_product else EPIC_URL})
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            issues.append({"title": str(item.get("title", ""))[:200] if isinstance(item, dict) else "",
                           "reason": str(exc)[:250]})
    return offers, issues
