#!/usr/bin/env python3
"""Conservative, source-linked daily digest. No generative AI or unverified events."""
import argparse
import datetime as dt
import email.utils
import hashlib
import html
import json
import os
import pathlib
import re
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from source_registry import CATEGORIES, DISPATCH_SOURCES, RESEARCH_TARGETS
import pokemon_news
from publishing_diagnostics import emit_outcome, classify_story

ROOT = pathlib.Path(__file__).resolve().parents[1]
INDEX = ROOT / "data" / "story-index.json"
POSTS = ROOT / "_posts"
TZ = ZoneInfo("America/Chicago")
MAX_FEED_BYTES = 8_000_000


class FeedTooLargeError(ValueError):
    """The response exceeded the bounded feed download size."""


def clean(value):
    value = re.sub(r"<[^>]*>", " ", value or "")
    return re.sub(r"\s+", " ", html.unescape(value)).strip()

def sentence_aware_excerpt(value, limit=1000):
    """Prefer complete sentences, then word boundaries; never slice mid-word."""
    text = clean(value)
    if len(text) <= limit:
        return text
    prefix = text[:limit + 1]
    # Prefer a complete sentence near the end of the available excerpt.
    ends = list(re.finditer(r"[.!?](?=\s|$)", prefix))
    if ends:
        end = ends[-1].end()
        if end >= limit // 2:
            return text[:end]
    # Otherwise truncate at a word boundary and indicate omitted content.
    cutoff = text.rfind(" ", 0, limit - 1)
    if cutoff < limit // 2:
        cutoff = limit - 1
    return text[:cutoff].rstrip(" ,;:") + "…"

def dispatch_preview(titles):
    """Write a compact sentence from the first two distinct Top Side Quests."""
    headlines = []
    for title in titles:
        title = clean(title)
        if title and title not in headlines:
            headlines.append(title)
        if len(headlines) == 2:
            break
    if not headlines:
        return ""

    # Keep two headlines readable in a card and retain the full lead when possible.
    limit = 105 if len(headlines) == 2 else 175
    quoted = [f"“{sentence_aware_excerpt(title, limit)}”" for title in headlines]
    return "Featured stories include " + " and ".join(quoted) + "."


def parse_date(raw):
    try:
        return email.utils.parsedate_to_datetime(raw).astimezone(dt.timezone.utc)
    except (TypeError, ValueError, IndexError):
        try:
            return dt.datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(dt.timezone.utc)
        except (TypeError, ValueError):
            return None

def read_feed(source, url):
    req = urllib.request.Request(url, headers={"User-Agent": "SideQuestDispatch/1.0 (RSS newsletter)"})
    with urllib.request.urlopen(req, timeout=18) as response:
        # One extra byte distinguishes an exact-size feed from a truncated one.
        data = response.read(MAX_FEED_BYTES + 1)
    if len(data) > MAX_FEED_BYTES:
        raise FeedTooLargeError(f"RSS/Atom feed exceeds {MAX_FEED_BYTES:,} byte download limit")
    root = ET.fromstring(data)
    entries = []
    for item in root.findall(".//item"):
        title = clean(item.findtext("title"))
        link = (item.findtext("link") or "").strip()
        date = parse_date(item.findtext("pubDate"))
        description = sentence_aware_excerpt(item.findtext("description"))
        if title and link.startswith("https://") and date:
            entries.append(dict(title=title, url=link, published=date, description=description, source=source))
    # Atom fallback
    ns = "{http://www.w3.org/2005/Atom}"
    for item in root.findall(f".//{ns}entry"):
        title = clean(item.findtext(f"{ns}title"))
        link_node = item.find(f"{ns}link")
        link = link_node.get("href", "") if link_node is not None else ""
        date = parse_date(item.findtext(f"{ns}published") or item.findtext(f"{ns}updated"))
        description = sentence_aware_excerpt(item.findtext(f"{ns}summary"))
        if title and link.startswith("https://") and date:
            entries.append(dict(title=title, url=link, published=date, description=description, source=source))
    return entries

def md(value):
    return re.sub(r"([\\*_`\[\]])", r"\\\1", clean(value))

def story_key(url):
    parts = urlsplit(url)
    path = parts.path.rstrip("/") or "/"
    query = urlencode(sorted((k,v) for k,v in parse_qsl(parts.query) if not k.lower().startswith("utm_") and k.lower() not in {"fbclid","gclid"}))
    normalized = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))
    return hashlib.sha256(normalized.encode()).hexdigest()

def should_skip_scheduled_run(scheduled, event_name, local_time):
    """Skip only the early DST cron, never a delayed scheduled execution."""
    return scheduled and event_name == "schedule" and local_time.hour < 7

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scheduled", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Inspect eligible stories without writing files")
    args = parser.parse_args()
    now = dt.datetime.now(dt.timezone.utc)
    local = now.astimezone(TZ)
    today = local.date().isoformat()
    if should_skip_scheduled_run(args.scheduled, os.environ.get("GITHUB_EVENT_NAME"), local):
        print("Before 07:00 Central; skipping early DST cron.")
        emit_outcome("early_dst_skip", date=today)
        return
    path = POSTS / f"{today}-side-quest-dispatch.md"
    if path.exists():
        print("Edition already exists; not overwriting it.")
        emit_outcome("already_exists", date=today, post=path.name)
        return
    history = json.loads(INDEX.read_text()) if INDEX.exists() else {"urls": {}}
    seen = history.get("urls", {})
    grouped = {}
    run_keys = set()
    diagnostics = {}
    for category, sources in DISPATCH_SOURCES.items():
        candidates = []
        errors = []
        website_coverage = {}
        for configured in sources:
            source, url = configured["name"], configured["url"]
            try:
                if configured["type"] == "rss":
                    candidates.extend(read_feed(source, url))
                elif configured.get("collector") == "pokemon-news":
                    records, coverage = pokemon_news.collect(source, url)
                    for record in records:
                        record["title"] = clean(record["title"])
                        record["description"] = sentence_aware_excerpt(record["description"])
                    candidates.extend(records)
                    website_coverage[configured["id"]] = coverage
                    for error in coverage["errors"]:
                        errors.append(f"{source}: {error}")
                        print(f"Website coverage gap ({source}): {error}")
                else:
                    raise ValueError("Unsupported dispatch collector")
            except Exception as error:
                errors.append(f"{source}: {type(error).__name__}")
                print(f"Source unavailable ({source}): {error}")
                if configured["type"] == "website":
                    website_coverage[configured["id"]] = {
                        "status": "failed", "discovered": None, "attempted": None,
                        "usable": 0, "failed": None, "not_attempted": None,
                        "errors": [f"{type(error).__name__}: {error}"],
                    }
        eligible = []
        reasons = {"future_dated": 0, "stale": 0, "previously_published": 0,
                   "duplicate_this_run": 0, "category_limit": 0}
        for item in sorted(candidates, key=lambda x: x["published"], reverse=True):
            reason = classify_story(item, now, seen, run_keys, story_key)
            if reason != "eligible":
                reasons[reason] += 1
                continue
            if len(eligible) >= 5:
                reasons["category_limit"] += 1
                continue
            item["key"] = story_key(item["url"])
            eligible.append(item)
            run_keys.add(item["key"])
        grouped[category] = eligible
        diagnostics[category] = {"sources": len(sources), "retrieved": len(candidates),
                                 "selected": len(eligible), "errors": errors,
                                 "rejected": reasons}
        if website_coverage:
            diagnostics[category]["website_coverage"] = website_coverage
    print("SOURCE_REPORT " + json.dumps(diagnostics, sort_keys=True))
    print("RESEARCH_ONLY_CATEGORIES " + ", ".join(RESEARCH_TARGETS))
    total = sum(map(len, grouped.values()))
    if not total:
        print("No fresh verified source items; no post created.")
        emit_outcome("no_fresh_stories", date=today, report=diagnostics)
        return
    title = f"Side Quest Dispatch – {local.strftime('%B')} {local.day}, {local.year}"
    highlights = sorted(
        (item for items in grouped.values() for item in items),
        key=lambda item: item["published"], reverse=True,
    )[:5]
    preview = dispatch_preview(item["title"] for item in highlights)
    lines = ["---", "layout: post", f'title: "{title}"', f"date: {today}",
             'description: "Fresh source-linked Disney, Pokémon, gaming, and world news."',
             f"homepage_excerpt: {json.dumps(preview, ensure_ascii=False)}",
             "tags: [news, pokemon, disney, gaming, oklahoma, concerts]",
             "---", "", "# 🎮 Side Quest Dispatch", "",
             "Your daily checkpoint for fresh headlines and hobby updates.", "",
             "## ⭐ Top Side Quests", ""]
    for item in highlights:
        lines.append(f"- [{md(item['title'])}]({item['url']})")
    lines += ["", "## 📰 Today's Dispatches", ""]
    quiet = []
    gaps = [category for category in CATEGORIES if diagnostics.get(category, {}).get("errors")]
    for category in CATEGORIES:
        items = grouped.get(category, [])
        if not items:
            if category not in gaps:
                quiet.append(category)
            continue
        lines += [f"## {category}", ""]
        for item in items:
            published_label = (
                dt.date.fromisoformat(item["publication_date"]).strftime("%B %d, %Y")
                if item.get("date_precision") == "day"
                else item["published"].astimezone(TZ).strftime("%B %d, %Y")
            )
            lines += [f"### {md(item['title'])}", "",
                      f"**Source:** [{md(item['source'])}]({item['url']})  ",
                      f"**Published:** {published_label}", "",
                      f"**What happened:** {md(item['description']) or 'See the original source for details.'}", "",
                      "**Why it matters:** This is a newly published update in a topic followed by Side Quest Dispatch readers. Read the linked source for full context.", ""]
            seen[item["key"]] = today
    if gaps:
        lines += ["## ⚠️ Source Coverage Gaps", "",
                  "Some sources could not be fully checked. Missing headlines in these categories do not prove no news:", "",
                  *[f"- {category}" for category in gaps], ""]
    lines += ["## 📅 Upcoming Side Quests", "",
              "No future events are listed without separately verifying event dates and current availability.", "",
              "## 🔭 What To Watch Tomorrow", "",
              "- Watch the linked official sources for follow-up announcements.",
              "- Check local venue calendars for newly listed upcoming events.",
              "- Look for fresh game updates, release details, and official promotions.", "",
              "## 💤 Quiet Categories", "",
              "No significant new updates today that affect fans directly.", "",
              ", ".join(quiet), "",
              "*Editorial note: This automated edition uses dated RSS feeds and official publisher article metadata. It does not independently fact-check article claims, validate future event dates, summarize full articles, or generate predictions. It deliberately omits unverified concerts, events, promo codes, and images.*", ""]
    if args.dry_run:
        emit_outcome("dry_run", date=today, selected=total, report=diagnostics, post=path.name)
        return
    POSTS.mkdir(parents=True, exist_ok=True)
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    history["urls"] = seen
    INDEX.write_text(json.dumps(history, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Created {path.name} with {total} feed items.")
    emit_outcome("generated", date=today, selected=total, report=diagnostics, post=path.name)

if __name__ == "__main__":
    main()
