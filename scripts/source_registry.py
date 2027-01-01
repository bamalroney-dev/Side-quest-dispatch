"""Load the shared source configuration and expose legacy dispatch views.

Phase 1: dispatch RSS, the approved Pokémon website collector, and discovery
targets are configuration-driven.
The briefing inventory is informational until the research contract migrates.
OSRS retains its existing shared endpoint via a stable source ID.
"""

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

REGISTRY_PATH = Path(__file__).resolve().parents[1] / "config" / "sources.json"


def _https_url(value):
    if not isinstance(value, str) or any(c.isspace() for c in value):
        return False
    try:
        parts = urlsplit(value)
        return (parts.scheme == "https" and bool(parts.hostname)
                and parts.username is None and parts.password is None
                and parts.port in (None, 443))
    except ValueError:
        return False


def load_registry(path=REGISTRY_PATH):
    """Fail closed on malformed config instead of silently dropping a source."""
    registry = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(registry, dict) or registry.get("schema_version") != 1:
        raise ValueError("Unsupported source registry schema version")
    categories = registry.get("categories")
    if (not isinstance(categories, list) or not categories
            or any(not isinstance(c, str) or not c.strip() for c in categories)
            or len(categories) != len(set(categories))):
        raise ValueError("Expected unique nonempty dispatch categories")
    sources = registry.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("Expected a nonempty sources list")
    ids = set()
    dispatch_urls = set()
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("Expected a source object")
        sid = source.get("id")
        if not isinstance(sid, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", sid) or sid in ids:
            raise ValueError(f"Missing, invalid or duplicate source ID: {sid}")
        ids.add(sid)
        if any(not isinstance(source.get(key), str) or not source[key].strip()
               for key in ("name", "category")):
            raise ValueError(f"Missing name/category for {sid}")
        if source.get("type") not in ("rss", "collector", "website") or not _https_url(source.get("url")):
            raise ValueError(f"Invalid source type or HTTPS URL for {sid}")
        if type(source.get("enabled")) is not bool:
            raise ValueError(f"Expected boolean enabled for {sid}")
        targets = source.get("targets")
        if (not isinstance(targets, list) or not targets
                or any(t not in ("dispatch", "briefing") for t in targets)
                or len(targets) != len(set(targets))):
            raise ValueError(f"Invalid targets for {sid}")
        if source["type"] == "website" and (
            source.get("collector") != "pokemon-news"
            or source["url"] != "https://www.pokemon.com/us/news"
        ):
            raise ValueError(f"Unapproved website collector or URL for {sid}")
        if "dispatch" in targets:
            if source["type"] not in ("rss", "website") or source["category"] not in categories:
                raise ValueError(f"Dispatch source {sid} needs RSS or an approved website and a configured category")
            if source["enabled"]:
                if source["url"] in dispatch_urls:
                    raise ValueError(f"Duplicate enabled dispatch URL for {sid}")
                dispatch_urls.add(source["url"])
    # The research worker currently relies on this endpoint regardless of dispatch
    # routing. A missing ID must never silently change the five-source contract.
    if "old-school-runescape" not in ids:
        raise ValueError("Missing required Old School RuneScape source ID")
    osrs = next(s for s in sources if s["id"] == "old-school-runescape")
    if osrs["type"] != "rss":
        raise ValueError("Old School RuneScape must remain an RSS source")
    targets = registry.get("research_targets")
    if (not isinstance(targets, dict)
            or any(category not in categories or not isinstance(urls, list)
                   or any(not _https_url(url) for url in urls)
                   for category, urls in targets.items())):
        raise ValueError("Invalid editorial research targets")
    return registry


def dispatch_sources(registry):
    """Preserve configured ordering and retain source type for routing."""
    groups = {}
    for source in registry["sources"]:
        if source["enabled"] and "dispatch" in source["targets"]:
            groups.setdefault(source["category"], []).append(source)
    return groups


def dispatch_feeds(registry):
    """Legacy RSS-only view for existing article-evidence consumers."""
    return {category: feeds for category, sources in dispatch_sources(registry).items()
            if (feeds := [(source["name"], source["url"])
                          for source in sources if source["type"] == "rss"])}


REGISTRY = load_registry()
CATEGORIES = REGISTRY["categories"]
FEEDS = dispatch_feeds(REGISTRY)
DISPATCH_SOURCES = dispatch_sources(REGISTRY)
# Research-only categories are not RSS endpoints. When a category gains RSS,
# its discovery links remain in config, but it is no longer research-only.
RESEARCH_TARGETS = {
    category: urls for category, urls in REGISTRY["research_targets"].items()
    if category not in DISPATCH_SOURCES
}


def source_by_id(source_id):
    return next(source for source in REGISTRY["sources"] if source["id"] == source_id)
