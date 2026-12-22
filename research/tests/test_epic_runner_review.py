import unittest
from datetime import datetime
from unittest.mock import patch

from research.epic_runner_review import review
from research.http import FetchError
from test_collection import fixture, FixtureClient
from test_verification import storefront

CATALOG = fixture("phase1d/epic-us-dec18.json")
PRODUCT = fixture("phase1d/plateup.html")


class RunnerReviewTests(unittest.TestCase):
    def replay(self, *results, day=18):
        now = datetime.fromisoformat(f"2026-12-{day}T20:31:10Z")
        with patch("research.gaming.datetime") as clock:
            clock.now.return_value = now
            return review(FixtureClient(*results), 101, lambda: now)

    def test_prior_rotation_cannot_pass_live_gate(self):
        report = self.replay(CATALOG, PRODUCT, CATALOG, PRODUCT)
        self.assertEqual(len(report["editorial_urls"]), 1)
        self.assertEqual(report["rotation_check"], "inconclusive")

    def test_new_verified_rotation(self):
        data = storefront("2026-12-23T16:00:00Z").replace(b"2026-11-26", b"2026-12-22")
        report = self.replay(data, data, day=22)
        self.assertEqual(report["rotation_check"], "passed")
        self.assertEqual(len(report["requests"]), 2)

    def test_product_denial_during_collection_or_recheck(self):
        for prefix in [(), (CATALOG, PRODUCT)]:
            report = self.replay(*prefix, CATALOG, FetchError("HTTP 403", 1, 403))
            self.assertEqual(report["editorial_urls"], [])
            self.assertTrue(report["coverage"]["http_403"])
            self.assertEqual(report["requests"][-1]["http_status"], 403)
            self.assertEqual(report["rotation_check"], "inconclusive")

    def test_catalog_unavailable_or_empty(self):
        for data, status in [(FetchError("HTTP 429", 1, 429), "unavailable"),
                             (b'{"data":{"Catalog":{"searchStore":{"elements":[],"paging":{"total":0}}}}}',
                              "confirmed_empty")]:
            report = self.replay(data)
            self.assertEqual(report["coverage"]["status"], status)
            self.assertEqual(report["rotation_check"], "inconclusive")
