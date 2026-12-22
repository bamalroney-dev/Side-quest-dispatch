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


class ProductEvidence(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_json = False
        self.parts = []
        self.products = []
        self.free_labels = []
        self.base_labels = set()
        self.base_pending = 0
        self.last_tag = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.last_tag = tag
        if tag == "div" and self.base_pending:
            self.base_pending -= 1
        else:
            self.base_pending = 0
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self.parts = []
            self.in_json = True
        label = attrs.get("aria-label") or ""
        if attrs.get("role") == "group":
            match = re.fullmatch(r"Free, was \$([0-9][0-9,]*\.\d{2}), -100%\. Sale ends .+\.", label)
            if match and float(match[1].replace(",", "")) > 0:
                self.free_labels.append(label)
                if self.base_pending:
                    self.base_labels.add(label)
            self.base_pending = 0

    def handle_data(self, data):
        if self.in_json:
            self.parts.append(data)
        elif data.strip():
            # Only associate the visible badge with the next adjacent price group.
            self.base_pending = 3 if self.last_tag == "span" and data.strip() == "Base Game" else 0

    def handle_endtag(self, tag):
        self.last_tag = None
        if tag not in {"span", "div"}:
            self.base_pending = 0
        if tag == "script" and self.in_json:
            self.in_json = False
            try:
                item = json.loads("".join(self.parts))
                if isinstance(item, dict) and item.get("@type") == "Product":
                    self.products.append(item)
            except ValueError:
                pass


def product_offer(product):
    """Select one exact USD offer. Never infer a free game from lowPrice alone."""
    outer = product.get("offers")
    if not isinstance(outer, dict):
        raise ValueError("Missing product offer")
    if outer.get("@type") == "Offer":
        offer = outer
    elif outer.get("@type") == "AggregateOffer":
        children = outer.get("offers")
        if (type(outer.get("offerCount")) is not int or outer["offerCount"] != 1
                or not isinstance(children, list) or len(children) != 1
                or outer.get("priceCurrency") != "USD"
                or any(type(outer.get(k)) not in (float, int) or outer[k] != 0
                       for k in ("lowPrice", "highPrice"))):
            raise ValueError("Ambiguous aggregate price or count")
        offer = children[0]
        if (not isinstance(offer, dict) or offer.get("@type") != "Offer"
                or not offer.get("name") or not offer.get("url")):
            raise ValueError("Missing nested offer identity")
    else:
        raise ValueError("Unknown product offer format")
    for field in ("name", "url"):
        if field in offer and offer[field] != product.get(field):
            raise ValueError("Product and offer identities disagree")
    return offer


def confirm_product(response, slug, title, end, *, edition, allow_base_badge=False):
    """Require agreement between exact PDP identity, US JSON-LD and promo deadline."""
    parts = urlsplit(response.url)
    if (parts.scheme, parts.hostname, parts.path) not in {
            ("https", EPIC_STORE, f"/p/{slug}"), ("https", EPIC_STORE, f"/en-US/p/{slug}")}:
        raise ValueError("Store redirected away from the exact offer")
    parser = ProductEvidence()
    parser.feed(response.body.decode("utf-8", errors="replace"))
    parser.close()
    if len(parser.products) != 1:
        raise ValueError("Expected one product on the exact store page")
    product = parser.products[0]
    offer = product_offer(product)
    if (product.get("url") != f"https://{EPIC_STORE}/p/{slug}"
            or str(product.get("name", "")).casefold() != title.casefold()
            or offer.get("category") != "VideoGame"
            or offer.get("availability") != "https://schema.org/InStock"
            or offer.get("priceCurrency") != "USD"
            or type(offer.get("price")) not in (int, float) or offer["price"] != 0):
        raise ValueError("Product identity, price or availability mismatch")
    if re.search(r"requires (?:the )?base game|free weekend|free trial", product.get("description", ""), re.I):
        raise ValueError("Product requires another game or offers temporary access")
    needs_badge = edition and not re.search(r"\bincludes (?:the )?base game\b", product.get("description", ""), re.I)
    if needs_badge and not allow_base_badge:
        raise ValueError("Missing full-game evidence")
    # Site JSON-LD may express inclusive end as 1ms later. Keep the API's earlier deadline.
    if abs(utc_date(offer.get("priceValidUntil")) - end) > timedelta(seconds=1):
        raise ValueError("Product deadline mismatch")
    # Require a matching former paid price and deadline in visible accessible price data.
    for label in parser.free_labels:
        date = label.split("Sale ends ", 1)[1].rstrip(".")
        try:
            displayed = datetime.strptime(date, "%m/%d/%Y at %I:%M %p UTC").replace(tzinfo=end.tzinfo)
        except ValueError:
            continue
        if displayed == end and (not needs_badge or label in parser.base_labels):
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
            categories = {c["path"].split("/")[0] for c in item.get("categories", [])}
            if categories & {"addons", "dlc", "demos", "trials", "consumables"}:
                continue
            if needs_product:
                if product_checks >= MAX_PRODUCT_CHECKS or fetch_product is None:
                    raise ValueError("Active promotion requires exact store-page verification")
                product_checks += 1
                try:
                    confirm_product(fetch_product(f"https://{EPIC_STORE}/p/{slug}?lang=en-US"),
                                    slug, title, end, edition=kind != "BASE_GAME",
                                    allow_base_badge=(kind == "OTHERS" and vaulted
                                                      and {"games", "freegames"} <= categories))
                except Exception as exc:
                    raise ValueError(f"Product verification unavailable: {type(exc).__name__}: {str(exc)[:160]}") from exc
            if claim in seen:
                raise ValueError("Duplicate active promotion identity")
            seen.add(claim)
            offers.append({"title": title, "claimUrl": claim, "deadline": end.isoformat().replace("+00:00", "Z"),
                           "subscriptionRequired": None if needs_product else False,
                           "window": {"starts_at": start.isoformat(), "ends_at": end.isoformat(), "market": "US"},
                           "evidence_url": f"https://{EPIC_STORE}/p/{slug}?lang=en-US" if needs_product else EPIC_URL})
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            issues.append({"title": str(item.get("title", ""))[:200] if isinstance(item, dict) else "",
                           "reason": str(exc)[:250]})
    return offers, issues
