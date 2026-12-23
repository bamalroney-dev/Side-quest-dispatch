#!/usr/bin/env python3
"""Discover Pokémon TCG announcement candidates from official Pokémon pages.

This deliberately produces a REVIEW QUEUE, not published product data. News
headlines are not enough to infer SKU, release date, variant or MSRP.
"""
import argparse
import datetime as dt
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import urllib.parse
import urllib.request
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "_data/pokemon_tcg_releases.json"
QUEUE = ROOT / "data/pokemon-tcg-review-queue.json"
SOURCES = (
    "https://www.pokemon.com/us/pokemon-tcg",
    "https://pokemon.gamespress.com/",
)
SCHEDULE_URL = "https://press.pokemon.com/en/Items/Schedule/Trading-Card-Game"
KEYWORDS = re.compile(r"pokemon[\s-]+tcg|trading.card.game|mega.evolution|elite.trainer.box|booster.bundle", re.I)
MAX_BYTES = 2_000_000

class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.href = None
        self.text = []
        self.headline = False
        self.headline_links = []
    def handle_starttag(self, tag, attrs):
        if tag == "div" and "headline" in (dict(attrs).get("class") or "").split():
            self.headline = True
        if tag == "a":
            self.product_link = "prod-name" in (dict(attrs).get("class") or "").split()
            self.href = dict(attrs).get("href")
            self.text = []
    def handle_data(self, value):
        if self.href is not None:
            self.text.append(value)
    def handle_endtag(self, tag):
        if tag == "a" and self.href is not None:
            link = (self.href, " ".join(self.text).strip())
            self.links.append(link)
            if self.headline and not self.product_link:
                self.headline_links.append(link)
            self.headline = False
            self.href = None
            self.text = []

def normalize_url(base, href):
    url = urllib.parse.urljoin(base, html.unescape(href))
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in {"www.pokemon.com", "pokemon.com", "press.pokemon.com", "pokemon.gamespress.com"} or parts.username is not None or parts.port not in (None, 443):
        return None
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))

def candidates_from_html(base, document):
    parser = Links()
    parser.feed(document)
    candidates = []
    publisher = urllib.parse.urlsplit(base)
    # The migrated newsroom has media assets and locale links alongside headlines.
    links = parser.headline_links if publisher.hostname == "pokemon.gamespress.com" else parser.links
    for href, title in links:
        url = normalize_url(base, href)
        normalized = unicodedata.normalize("NFKD", title + " " + (url or ""))
        normalized = "".join(c for c in normalized if not unicodedata.combining(c))
        if not url or not title or not KEYWORDS.search(normalized):
            continue
        parts = urllib.parse.urlsplit(url)
        if urllib.parse.urlsplit(href).fragment:
            continue
        if parts.hostname in {"www.pokemon.com", "pokemon.com"}:
            if not re.fullmatch(r"/us/(?:pokemon-news|news)/[^/]+", parts.path):
                continue
        elif parts.hostname == "pokemon.gamespress.com":
            if not re.fullmatch(r"/[A-Za-z0-9][A-Za-z0-9-]+", parts.path):
                continue
        elif not re.fullmatch(r"/en/(?:releases/|products/)?[^/]+", parts.path):
            continue
        if title.strip() == "English" or parts.path.endswith("/ExternalRedirect"):
            continue
        if url.rstrip("/") == base.rstrip("/"):
            continue
        candidates.append({"title": re.sub(r"\s+", " ", title).strip(), "source_url": url,
                           "release_date": None, "msrp_usd": None,
                           "msrp_verified": False, "review_status": "needs_verification"})
    return candidates

def publisher_identity(url):
    """Match exact legacy press release slugs to the migrated newsroom."""
    parts = urllib.parse.urlsplit(url)
    if parts.hostname == "press.pokemon.com" and parts.path.startswith("/en/releases/"):
        slug = parts.path.removeprefix("/en/releases/").rstrip("/")
        if slug and "/" not in slug and not parts.query:
            return f"https://pokemon.gamespress.com/{slug}"
    return url


class ScheduleProducts(Links):
    """Read only dated, linked product rows, never generic navigation."""
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row_start = None
        self.in_date = False
        self.date = []

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if tag == "tr":
            self.row_start = len(self.links)
            self.date = []
        if tag == "td" and "td-date" in (dict(attrs).get("class") or "").split():
            self.in_date = True

    def handle_data(self, data):
        super().handle_data(data)
        if self.in_date:
            self.date.append(data)

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag == "td":
            self.in_date = False
        if tag == "tr" and self.row_start is not None:
            try:
                day = dt.datetime.strptime(" ".join("".join(self.date).split()), "%B %d, %Y").date()
                self.rows.extend((href, title, day) for href, title in self.links[self.row_start:])
            except ValueError:
                pass
            self.row_start = None


def schedule_candidates(base, document, today):
    parser = ScheduleProducts()
    parser.feed(document)
    parser.close()
    rows = []
    for href, title, day in parser.rows:
        url = normalize_url(base, href)
        if (not url or urllib.parse.urlsplit(url).hostname != "press.pokemon.com"
                or not re.fullmatch(r"/en/products/[^/]+", urllib.parse.urlsplit(url).path)
                or not today - dt.timedelta(days=60) <= day <= today + dt.timedelta(days=365)):
            continue
        norm = unicodedata.normalize("NFKD", title)
        if not KEYWORDS.search("".join(c for c in norm if not unicodedata.combining(c))):
            continue
        rows.append({"title": " ".join(title.split()), "source_url": url, "release_date": None,
                     "msrp_usd": None, "msrp_verified": False, "review_status": "needs_verification"})
    return rows


def deduplicate(candidates, existing):
    known_urls = {publisher_identity(p.get("source", "").rstrip("/")) for p in existing}
    seen = set()
    result = []
    for item in candidates:
        key = publisher_identity(item["source_url"].rstrip("/"))
        if key in known_urls or key in seen:
            continue
        seen.add(key)
        result.append(item)
    return sorted(result, key=lambda x: (x["title"].lower(), x["source_url"]))

def validate_dataset(data):
    ids = set()
    for p in data["products"]:
        assert p.get("id") and p["id"] not in ids, "Duplicate or missing product id"
        ids.add(p["id"])
        assert p.get("source", "").startswith("https://"), "Official source URL required"
        assert p.get("msrp_usd") is None or p.get("msrp_verified") is True, "Unverified MSRP"
        assert p.get("reference_price_usd") is None or p.get("reference_price_source"), "Reference price missing source"
        date = p.get("release_date", p.get("date", ""))
        assert re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", date), "Invalid release date"
        if len(date) == 10:
            dt.date.fromisoformat(date)

def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "SideQuestDispatch/1.0 (editorial discovery)"})
    with urllib.request.urlopen(request, timeout=20) as response:
        document = response.read(MAX_BYTES + 1)
        if len(document) > MAX_BYTES:
            raise ValueError("Response exceeds byte limit")
        final = response.geturl()
        if not normalize_url(final, final):
            raise ValueError("Unexpected discovery redirect")
        return final, document.decode("utf-8", errors="replace")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    data = json.loads(DATA.read_text())
    validate_dataset(data)
    discovered = []
    errors = []
    for url in SOURCES:
        try:
            final, document = fetch(url)
            found = candidates_from_html(final, document)
            if not found:
                raise ValueError("No valid TCG candidates")
            discovered.extend(found)
        except Exception as exc:
            errors.append({"source": url, "error_type": type(exc).__name__})
    if errors:
        try:
            final, document = fetch(SCHEDULE_URL)
            fallback = schedule_candidates(final, document, dt.datetime.now(dt.timezone.utc).date())
            if not fallback:
                raise ValueError("No current dated schedule products")
            discovered.extend(fallback)
        except Exception as exc:
            errors.append({"source": SCHEDULE_URL, "error_type": type(exc).__name__})
    if not discovered:
        raise SystemExit("All official discovery sources failed; queue unchanged")
    current = json.loads(QUEUE.read_text()) if QUEUE.exists() else {"candidates": []}
    previous = current.get("candidates", [])
    combined = deduplicate(previous + discovered, data["products"])
    result = {"schema_version": 1, "candidates": combined}
    print(json.dumps({"new_candidates": len(combined) - len(previous), "total_candidates": len(combined),
                      "source_errors": errors}, indent=2))
    if not args.dry_run:
        QUEUE.parent.mkdir(parents=True, exist_ok=True)
        QUEUE.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")

if __name__ == "__main__":
    main()
