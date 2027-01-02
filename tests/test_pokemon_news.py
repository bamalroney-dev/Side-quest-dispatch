"""Offline regressions for official Pokémon news and dispatch integration."""

import contextlib
import datetime as dt
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_dispatch as dispatch
import pokemon_news as news
from dispatch_summary import parse_result, render
from publishing_diagnostics import classify_story

A = news.NEWS_URL + "/new-article"
B = news.NEWS_URL + "/second-article"
C = news.NEWS_URL + "/third-article"


def listing(*urls):
    return '<html><head><title>Latest News | Pokemon.com</title></head><body>' + "".join(
        f'<a href="{url}">Read</a>' for url in urls
    ) + '</body></html>'


def article(url=A, date="2027-01-01", extra=""):
    return f'''<html><head><title>New Pokémon news</title>
      <link rel="canonical" href="{url}">
      <meta property="og:title" content="New Pokémon news">
      <meta name="description" content="Summary &amp; details.">
      <meta name="pkm-publish-date" content="{date}">
      <meta name="pkm-modified-date" content="2099-01-01">
      {extra}</head><body><h1>New Pokémon news</h1></body></html>'''


class PokémonNewsTests(unittest.TestCase):
    def test_listing_normalizes_and_filters_urls(self):
        self.assertEqual(news.listing_links(listing(
            A, "/us/news/new-article/?utm_source=x", B,
            "https://outside.example/us/news/external", "/uk/news/other",
            "/us/news/all/cards", "https://www.pokemon.com.evil.example/us/news/fake",
            "/us/news", "https://user@www.pokemon.com/us/news/credential",
        )), [A, B])

    def test_listing_missing_links_or_interstitial_fails(self):
        for html in (listing("/us/news"), "<title>Access Denied</title>", "<iframe></iframe>"):
            with self.subTest(html=html), self.assertRaises(news.NewsSourceError):
                news.listing_links(html)

    def test_article_uses_publisher_date_and_description(self):
        record = news.parse_article(article(), A, "Pokémon News")
        self.assertEqual(record["title"], "New Pokémon news")
        self.assertEqual(record["description"], "Summary & details.")
        self.assertEqual(record["publication_date"], "2027-01-01")
        self.assertEqual(record["date_precision"], "day")
        self.assertEqual(record["published"], dt.datetime(2027, 1, 1, 5, tzinfo=dt.timezone.utc))

    def test_actual_timestamp_uses_offset(self):
        record = news.parse_article(article(date="2027-01-01T10:30:00-05:00"), A, "Pokémon News")
        self.assertEqual(record["date_precision"], "timestamp")
        self.assertEqual(record["published"], dt.datetime(2027, 1, 1, 15, 30, tzinfo=dt.timezone.utc))
        self.assertNotIn("publication_date", record)

    def test_missing_invalid_or_conflicting_dates_and_canonical_held(self):
        for html in (
            article(date=""),
            article(date="not-a-date"),
            article(date="2027-01-01T10:30:00"),  # lacks timezone
            article(extra='<meta name="pkm-publish-date" content="2027-02-02">'),
            article(url=B),
            article(extra='<meta property="og:title" content="Conflicting title">'),
        ):
            with self.subTest(html=html), self.assertRaises(news.NewsSourceError):
                news.parse_article(html, A, "Pokémon News")

    def test_age_and_existing_url_history_still_apply(self):
        now = dt.datetime(2027, 1, 1, 14, tzinfo=dt.timezone.utc)
        def classify(date, seen=None):
            return classify_story(news.parse_article(article(date=date), A, "Pokémon News"),
                                  now, seen or {}, set(), dispatch.story_key)
        self.assertEqual(classify("2027-01-01"), "eligible")
        self.assertEqual(classify("2026-12-31"), "eligible")
        self.assertEqual(classify("2026-12-30"), "stale")
        self.assertEqual(classify("2027-01-02"), "future_dated")
        self.assertEqual(classify("2027-01-01", {dispatch.story_key(A): "2026-12-31"}),
                         "previously_published")

    def test_listing_access_failure_does_not_fetch_article_pages(self):
        calls = []
        def fetch(url, timeout):
            calls.append(url)
            return "<title>Access Denied</title>"
        with self.assertRaises(news.NewsAccessError):
            news.collect("Pokémon News", news.NEWS_URL, fetch=fetch)
        self.assertEqual(calls, [news.NEWS_URL])

    def test_redirect_cannot_leave_article(self):
        from urllib.request import Request
        with self.assertRaises(news.NewsAccessError):
            news.SamePageRedirect().redirect_request(
                Request(A), None, 301, "", {}, "https://elsewhere.example/news"
            )

    def test_partial_coverage_and_stop_on_rate_limit(self):
        calls = []
        def fetch(url, timeout):
            calls.append(url)
            if url == news.NEWS_URL:
                return listing(A, B, C)
            if url == A:
                return article(A)
            raise HTTPError(url, 429, "Too Many Requests", {}, None)
        records, report = news.collect("Pokémon News", news.NEWS_URL, fetch=fetch)
        self.assertEqual(calls, [news.NEWS_URL, A, B])
        self.assertEqual(len(records), 1)
        self.assertEqual((report["status"], report["discovered"], report["attempted"],
                          report["usable"], report["failed"], report["not_attempted"]),
                         ("degraded", 3, 2, 1, 1, 1))
        self.assertTrue(any("HTTP 429" in x for x in report["errors"]))

    def test_budget_limits_article_requests(self):
        urls = [news.NEWS_URL + f"/article-{i}" for i in range(15)]
        calls = []
        def fetch(url, timeout):
            calls.append(url)
            return listing(*urls) if url == news.NEWS_URL else article(url)
        records, report = news.collect("Pokémon News", news.NEWS_URL, fetch=fetch)
        self.assertEqual(len(calls), news.MAX_ARTICLES + 1)  # listing plus bounded details
        self.assertEqual(report["discovered"], 15)
        self.assertEqual(report["not_attempted"], 3)
        self.assertEqual(report["status"], "degraded")
        self.assertEqual(len(records), news.MAX_ARTICLES)

    def test_time_budget_stops_before_article_fetch(self):
        calls = []
        def fetch(url, timeout):
            calls.append(url)
            return listing(A)
        ticks = iter([0, 91])
        records, report = news.collect("Pokémon News", news.NEWS_URL, fetch=fetch, clock=lambda: next(ticks))
        self.assertEqual(calls, [news.NEWS_URL])
        self.assertEqual(records, [])
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["not_attempted"], 1)

    def test_dispatch_retains_verified_records_and_discloses_partial_coverage(self):
        source = dict(id="pokemon-news", name="Pokémon News", type="website",
                      url=news.NEWS_URL, collector="pokemon-news")
        now = dt.datetime.now(dispatch.TZ).date().isoformat()
        record = news.parse_article(article(date=now), A, source["name"])
        coverage = {"status":"degraded", "discovered":2, "attempted":2, "usable":1,
                    "failed":1, "not_attempted":0, "errors":["second article unavailable"]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            posts, index = root / "_posts", root / "data" / "story-index.json"
            with (patch.object(dispatch, "POSTS", posts),
                  patch.object(dispatch, "INDEX", index),
                  patch.object(dispatch, "DISPATCH_SOURCES", {"Pokémon": [source]}),
                  patch.object(news, "collect", return_value=([record], coverage)),
                  patch.object(sys, "argv", ["build_dispatch.py", "--dry-run"]),
                  contextlib.redirect_stdout(io.StringIO()) as out):
                dispatch.main()
            result = parse_result(out.getvalue())
            self.assertEqual(result["selected"], 1)
            self.assertEqual(result["categories"]["Pokémon"]["website_coverage"]["pokemon-news"], coverage)
            self.assertIn("Website source coverage", render(result))
            self.assertFalse(posts.exists())
            self.assertFalse(index.exists())
            # Exercise rendering only in an isolated temporary directory.
            with (patch.object(dispatch, "POSTS", posts),
                  patch.object(dispatch, "INDEX", index),
                  patch.object(dispatch, "DISPATCH_SOURCES", {"Pokémon": [source]}),
                  patch.object(news, "collect", return_value=([record], coverage)),
                  patch.object(sys, "argv", ["build_dispatch.py"]),
                  contextlib.redirect_stdout(io.StringIO())):
                dispatch.main()
            content = next(posts.glob("*.md")).read_text()
            self.assertIn("## ⚠️ Source Coverage Gaps", content)
            self.assertIn("- Pokémon", content)
            self.assertIn(dt.date.fromisoformat(now).strftime("%B %d, %Y"), content)
            self.assertIn(dispatch.story_key(A), json.loads(index.read_text())["urls"])


if __name__ == "__main__":
    unittest.main()
