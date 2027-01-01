"""Regression coverage for the configuration-only dispatch migration."""

import contextlib
import copy
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_dispatch as dispatch
import source_registry as registry
from dispatch_summary import parse_result


class RegistryTests(unittest.TestCase):
    def load(self, document):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            return registry.load_registry(path)

    def test_projection_obeys_enabled_and_targets_not_hardcoded_feed_counts(self):
        expected = {}
        for source in registry.REGISTRY["sources"]:
            if source["enabled"] and "dispatch" in source["targets"] and source["type"] == "rss":
                expected.setdefault(source["category"], []).append((source["name"], source["url"]))
        self.assertEqual(list(registry.FEEDS.items()), list(expected.items()))
        self.assertEqual(registry.CATEGORIES, registry.REGISTRY["categories"])

    def test_new_category_and_feed_flow_through_dispatch_without_python_changes(self):
        document = copy.deepcopy(registry.REGISTRY)
        document["categories"].append("New category")
        document["sources"].append(dict(
            id="fixture", name="Fixture", category="New category", type="rss",
            url="https://example.org/feed", enabled=True, targets=["dispatch"],
        ))
        document["sources"].append(dict(
            id="disabled-fixture", name="Disabled", category="New category", type="rss",
            url="https://example.org/disabled", enabled=False, targets=["dispatch"],
        ))
        configured = self.load(document)
        feeds = registry.dispatch_feeds(configured)
        self.assertEqual(feeds["New category"], [("Fixture", "https://example.org/feed")])

        item = dict(title="Fixture update", url="https://example.org/fresh",
                    published=dt.datetime.now(dt.timezone.utc)-dt.timedelta(minutes=1),
                    description="Fresh story.", source="Fixture")
        with tempfile.TemporaryDirectory() as tmp:
            posts = Path(tmp) / "_posts"
            index = Path(tmp) / "data" / "story-index.json"
            def fake_feed(name, url):
                return [item] if url == "https://example.org/feed" else []
            with (patch.object(dispatch, "CATEGORIES", configured["categories"]),
                  patch.object(dispatch, "DISPATCH_SOURCES", registry.dispatch_sources(configured)),
                  patch.object(dispatch.pokemon_news, "collect", return_value=([], {"status":"ok", "errors":[]})),
                  patch.object(dispatch, "POSTS", posts),
                  patch.object(dispatch, "INDEX", index),
                  patch.object(dispatch, "read_feed", side_effect=fake_feed) as fetched,
                  patch.object(sys, "argv", ["build_dispatch.py", "--dry-run"]),
                  contextlib.redirect_stdout(io.StringIO()) as out):
                dispatch.main()
            self.assertEqual(parse_result(out.getvalue())["outcome"], "dry_run")
            self.assertEqual(parse_result(out.getvalue())["categories"]["New category"]["selected"], 1)
            self.assertNotIn(("Disabled", "https://example.org/disabled"), [c.args for c in fetched.call_args_list])
            self.assertFalse(posts.exists())
            self.assertFalse(index.exists())

    def test_disabling_dispatch_osrs_does_not_remove_shared_source(self):
        document = copy.deepcopy(registry.REGISTRY)
        osrs = next(s for s in document["sources"] if s["id"] == "old-school-runescape")
        osrs["targets"] = ["briefing"]
        configured = self.load(document)
        self.assertNotIn("Old School RuneScape", registry.dispatch_feeds(configured))
        with patch.object(registry, "REGISTRY", configured):
            self.assertEqual(registry.source_by_id("old-school-runescape")["url"], osrs["url"])

    def test_only_approved_website_collector_can_be_routed_to_dispatch(self):
        document = copy.deepcopy(registry.REGISTRY)
        document["sources"] = [s for s in document["sources"] if s["type"] != "website"]
        category = document["categories"][0]
        website = dict(
            id="fixture-website", name="Official news", type="website",
            category=category, url="https://www.pokemon.com/us/news",
            enabled=True, targets=["dispatch"], collector="pokemon-news",
        )
        document["sources"].append(website)
        configured = self.load(document)
        self.assertIn(website, registry.dispatch_sources(configured)[category])
        self.assertNotIn((website["name"], website["url"]),
                         registry.dispatch_feeds(configured).get(category, []))
        for field, value in (("collector", "generic"), ("url", "https://example.org/news")):
            broken = copy.deepcopy(document)
            broken["sources"][-1][field] = value
            with self.assertRaises(ValueError):
                self.load(broken)

    def test_duplicate_ids_rejected(self):
        document = copy.deepcopy(registry.REGISTRY)
        document["sources"].append(copy.deepcopy(document["sources"][0]))
        with self.assertRaises(ValueError):
            self.load(document)

    def test_reject_invalid_config(self):
        for field, value in (
            ("id", "INVALID ID"),
            ("url", "http://example.org/feed"),
            ("url", "https://user:secret@example.org/feed"),
            ("category", ""),
            ("type", "collector"),
            ("enabled", "yes"),
            ("targets", ["invalid"]),
        ):
            with self.subTest(field=field, value=value):
                document = copy.deepcopy(registry.REGISTRY)
                document["sources"].append(dict(id="invalid-test", name="Test", category=document["categories"][0], type="rss", url="https://example.invalid/feed", enabled=True, targets=["dispatch"]))
                document["sources"][-1][field] = value
                with self.assertRaises(ValueError):
                    self.load(document)


if __name__ == "__main__":
    unittest.main()
