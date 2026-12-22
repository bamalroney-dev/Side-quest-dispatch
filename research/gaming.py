"""Official gaming announcements and store promotions."""

import json
import re
from calendar import month_name
from scripts.epic_offers import active_offers, catalog_entries, EPIC_URL, EPIC_STORE
from datetime import datetime, timezone
from functools import partial
from urllib.parse import urljoin, urlsplit

from jsonschema import ValidationError

from scripts.pokemon_tcg_discovery import Links, SOURCES as POKEMON_URLS, SCHEDULE_URL, candidates_from_html, schedule_candidates
from scripts.source_registry import FEEDS

from .checks import collect_endpoints, check_endpoint
from .parsing import article, rss_articles

POKEMON = "Pokémon TCG"
POKEMON_HOSTS = {"www.pokemon.com": "www.pokemon.com", "pokemon.com": "www.pokemon.com",
                 "press.pokemon.com": "press.pokemon.com", "pokemon.gamespress.com": "pokemon.gamespress.com"}
OSRS = "Old School RuneScape"
OSRS_URL = FEEDS[OSRS][0][1]
OSRS_HOSTS = {"secure.runescape.com": "secure.runescape.com",
              "oldschool.runescape.com": "oldschool.runescape.com"}
LUNA = "Amazon Luna (Prime Gaming)"
LUNA_HOST = "www.amazongamestudios.com"
LUNA_URL = f"https://{LUNA_HOST}/en-us/news/"
LUNA_PATH = re.compile(r"/en-us/news/articles/luna-([a-z]+)-(\d{4})/?")
MONTHS = {name.lower(): number for number, name in enumerate(month_name) if name}
EPIC = "Epic Games Store"
EPIC_API = "store-site-backend-static.ak.epicgames.com"



def pokemon_articles(response, method):
    records, skipped = [], 0
    path = urlsplit(response.url).path
    if path.endswith("/ExternalRedirect"):
        raise ValueError("Pokemon press landing redirected to external redirect interstitial")
    document = response.body.decode("utf-8", errors="replace")
    if "Pardon Our Interruption" in document:
        raise ValueError("Publisher returned an access challenge instead of article HTML")
    for candidate in candidates_from_html(response.url, document):
        url = candidate["source_url"]
        try:
            records.append(article(POKEMON, POKEMON_HOSTS, candidate["title"], url, method,
                                   review_status=candidate["review_status"]))
        except (ValueError, ValidationError):
            skipped += 1
    return records, skipped


def collect_pokemon(client):
    records, health = collect_endpoints(client, POKEMON, "website", POKEMON_URLS, POKEMON_HOSTS,
                                        "text/html", pokemon_articles)
    if health["status"] != "ok":
        def parse_schedule(response, method):
            candidates = schedule_candidates(response.url, response.body.decode("utf-8", errors="replace"),
                                             datetime.now(timezone.utc).date())
            return [article(POKEMON, POKEMON_HOSTS, c["title"], c["source_url"], method,
                            review_status=c["review_status"]) for c in candidates], 0
        fallback, check = check_endpoint(client, POKEMON, "website", SCHEDULE_URL,
                                         POKEMON_HOSTS, "text/html", parse_schedule)
        check["role"] = "official_schedule_fallback"
        health["checks"].append(check)
        if fallback:
            records.extend(fallback)
            health.update(status="degraded", method="website")
    health["coverage"] = {"ok": "publisher_and_press", "degraded": "partial",
                          "failed": "unknown"}[health["status"]]
    return records, health


def collect_osrs(client):
    parse = partial(rss_articles, source=OSRS, hosts=OSRS_HOSTS, expected_title=OSRS)
    return collect_endpoints(client, OSRS, "rss", (OSRS_URL,), OSRS_HOSTS,
                             "application/rss+xml, application/xml, text/xml", parse)


def luna_articles(response, method):
    links = Links()
    links.feed(response.body.decode("utf-8", errors="replace"))
    links.close()
    updates, skipped = [], 0
    for href, title in links.links:
        if not re.fullmatch(r"Luna .+ Content Update", title.strip(), re.IGNORECASE):
            continue
        url = urljoin(response.url, href)
        match = LUNA_PATH.fullmatch(urlsplit(url).path)
        if not match or match[1] not in MONTHS:
            continue
        try:
            record = article(LUNA, {LUNA_HOST: LUNA_HOST}, title, url, method,
                             review_status="needs_verification")
        except (ValueError, ValidationError):
            skipped += 1
            continue
        updates.append(((int(match[2]), MONTHS[match[1]]), record))
    newest = max(updates, key=lambda update: update[0])[1] if updates else None
    return [newest] if newest else [], skipped


def collect_luna(client):
    return collect_endpoints(client, LUNA, "website", (LUNA_URL,), {LUNA_HOST},
                             "text/html", luna_articles)


def epic_catalog(body):
    payload = json.loads(body)
    try:
        catalog_entries(payload)
    except (KeyError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
        raise ValueError("Invalid Epic catalog") from exc
    return payload


def epic_articles(response, method, *, now, fetch_product=None):
    offers, issues = active_offers(json.loads(response.body), now, fetch_product=fetch_product)
    records, skipped = [], len(issues)
    for offer in offers:
        try:
            records.append(article(EPIC, {EPIC_STORE: EPIC_STORE}, offer["title"],
                                   offer["claimUrl"], method, review_status="needs_verification",
                                   offer_window=offer["window"]))
        except (ValueError, ValidationError):
            skipped += 1
    return records, skipped


def epic_product(client, url):
    return client.get(url, source=EPIC, hosts={EPIC_STORE}, accept="text/html")


def collect_epic(client):
    now = datetime.now(timezone.utc)
    details = []
    def parse(response, method):
        offers, issues = active_offers(epic_catalog(response.body), now,
                                       fetch_product=lambda url: epic_product(client, url))
        details.extend(issues)
        return [article(EPIC, {EPIC_STORE: EPIC_STORE}, offer["title"], offer["claimUrl"],
                        method, review_status="needs_verification", offer_window=offer["window"])
                for offer in offers], len(issues)
    records, health = collect_endpoints(client, EPIC, "store_api", (EPIC_URL,), {EPIC_API},
                                        "application/json", parse, allow_empty=True)
    health["coverage"] = ("unknown" if health["status"] == "failed" else
                          "partial" if health["status"] == "degraded" else
                          "active_offers" if records else "no_active_eligible_offers")
    health["coverage_issues"] = details
    health["catalog_validated"] = health["status"] == "ok"
    return records, health
