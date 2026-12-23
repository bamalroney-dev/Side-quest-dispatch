import unittest
from datetime import datetime
from unittest.mock import patch

from research.epic_runner_review import review
from research.gaming import EPIC_URL
from research.http import FetchError
from test_collection import fixture, FixtureClient


class RunnerReviewTests(unittest.TestCase):
    def replay(self, data):
        now = datetime.fromisoformat("2026-12-18T20:31:10Z")
        client = FixtureClient(data)
        with patch("research.gaming.datetime") as clock:
            clock.now.return_value = now
            result = review(client, 101, lambda: now)
        self.assertEqual(client.urls, [EPIC_URL])
        return result

    def test_single_request_reaches_tracker_and_editorial(self):
        result = self.replay(fixture("phase1d/epic-us-dec18.json"))
        self.assertEqual(result["coverage"]["status"], "complete")
        self.assertEqual(result["editorial_urls"], [result["offers"][0]["claimUrl"]])
        self.assertEqual(result["offers"][0]["title"], "PlateUp!")

    def test_catalog_failure_is_distinct_from_empty(self):
        for data, status in [(FetchError("HTTP 403", 1, 403), "unavailable"), (b"invalid", "unavailable"),
                             (b'{"data":{"Catalog":{"searchStore":{"elements":[],"paging":{"total":0}}}}}',
                              "confirmed_empty")]:
            result = self.replay(data)
            self.assertEqual(result["coverage"]["status"], status)
            self.assertEqual(result["tracker"], status)
            self.assertEqual(result["editorial_urls"], [])
