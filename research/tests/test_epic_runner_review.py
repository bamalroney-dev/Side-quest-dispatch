import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from research.epic_runner_review import review
from research.epic_fallback import check
from research.epic_handoff import consume, requested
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

class IndependentReviewTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.fromisoformat("2026-12-18T20:31:10Z")
        patcher = patch("research.gaming.datetime")
        self.clock = patcher.start()
        self.addCleanup(patcher.stop)
        self.clock.now.return_value = self.now
        self.report = review(FixtureClient(CATALOG, FetchError("HTTP 403", 1, 403)), 101, lambda: self.now)

    def test_two_fresh_checks_create_review_only(self):
        for report in (self.report, review(FixtureClient(CATALOG, PRODUCT, CATALOG,
                              FetchError("HTTP 403", 1, 403)), 101, lambda: self.now)):
            client = FixtureClient(CATALOG, PRODUCT, CATALOG, PRODUCT)
            result = check(report, client, lambda: self.now)
            self.assertEqual(result["status"], "verified_for_review")
            self.assertEqual(len(client.urls), 4)
            self.assertIn("Dec 19, 2026 at 10:00 AM CST", result["draft"])
            self.assertIn("Subscription requirement unconfirmed", result["draft"])
            self.assertIn("one offer", result["draft"])
            self.assertNotIn("coverage complete", result["draft"])
            self.assertNotIn("latest.json", result["draft"])
            self.assertEqual(report["editorial_urls"], [])
            self.assertEqual(report["rotation_check"], "inconclusive")

    def test_refused_or_changed_evidence_remains_pending(self):
        changed = CATALOG.replace(b"7b086ec5", b"9b086ec5")
        for responses in [(changed,), (CATALOG, PRODUCT, changed),
                          (CATALOG, FetchError("HTTP 403", 1, 403)),
                          (CATALOG, PRODUCT, CATALOG, PRODUCT.replace(b"PlateUp!", b"Another")),
                          (CATALOG, PRODUCT, CATALOG, PRODUCT.replace(b"16:00", b"17:00"))]:
            with self.assertRaises(ValueError):
                check(self.report, FixtureClient(*responses), lambda: self.now)

    def test_stale_and_future_requests_rejected_before_network(self):
        for offset in (timedelta(hours=1), timedelta(seconds=-1), timedelta(days=2)):
            with self.assertRaises(ValueError):
                check(self.report, FixtureClient(), lambda: self.now + offset)

    def test_report_cannot_supply_a_request_destination(self):
        self.report["fallback_requests"][0]["offer"]["product_url"] = "https://example.org/p/plateup-a99631"
        client = FixtureClient(CATALOG)
        with self.assertRaises(ValueError):
            check(self.report, client, lambda: self.now)
        self.assertEqual(len(client.urls), 1)

    def test_no_request_for_other_failures(self):
        for responses in [(FetchError("HTTP 403", 1, 403),), (CATALOG, FetchError("HTTP 429", 1, 429)),
                          (CATALOG, PRODUCT.replace(b"PlateUp!", b"Other"))]:
            report = review(FixtureClient(*responses), 101, lambda: self.now)
            self.assertFalse(report["fallback_requests"])

    def test_automatic_handoff_keeps_original_status(self):
        self.report.update(attempt=1, commit="abc")
        client = FixtureClient(CATALOG, PRODUCT, CATALOG, PRODUCT)
        result = consume(self.report, 101, 1, "abc", client, lambda: self.now)
        self.assertEqual(result["status"], "verified_for_review")
        self.assertTrue(result["review_only"])
        self.assertEqual(result["rotation_check"], "inconclusive")
        self.assertEqual(len(client.urls), 4)

    def test_automatic_handoff_rejects_wrong_producer_before_network(self):
        self.report.update(attempt=1, commit="abc")
        for args in [(102, 1, "abc"), (101, 2, "abc"), (101, 1, "other")]:
            with self.assertRaises(ValueError):
                consume(self.report, *args, FixtureClient(), lambda: self.now)

    def test_auto_trigger_only_for_single_product_denial(self):
        self.assertTrue(requested(self.report))
        self.assertFalse(requested(dict(self.report, fallback_requests=[])))
        self.assertFalse(requested(dict(self.report, fallback_requests=self.report["fallback_requests"] * 2)))
        self.assertFalse(requested(dict(self.report, rotation_check="passed")))
        self.report["requests"][-1]["endpoint"] = "catalog"
        self.assertFalse(requested(self.report))

    def test_automatic_handoff_stops_on_refusal_or_expiry(self):
        self.report.update(attempt=1, commit="abc")
        for offset in (0, 60):
            client = FixtureClient(CATALOG, FetchError("HTTP 403", 1, 403))
            result = consume(self.report, 101, 1, "abc", client, lambda: self.now + timedelta(minutes=offset))
            self.assertEqual(result["status"], "pending")
            self.assertIsNone(result["draft"])
            self.assertEqual(len(client.urls), 0 if offset else 2)
