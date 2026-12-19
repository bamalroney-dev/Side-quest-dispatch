"""Offline evidence checks for the December US rotation."""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from scripts.epic_offers import active_offers, utc_date

ROOT = Path(__file__).parent / "fixtures" / "phase1d"


class EpicRotation(unittest.TestCase):
    def setUp(self):
        self.payload = json.loads((ROOT / "epic-us-dec18.json").read_text())
        self.now = utc_date("2026-12-18T20:31:10Z")

    def test_denied_product_is_uncertain_and_upcoming_is_ignored(self):
        calls = []

        def denied(url):
            calls.append(url)
            raise PermissionError("HTTP 403")

        offers, issues = active_offers(self.payload, self.now, fetch_product=denied)
        self.assertEqual(offers, [])
        self.assertEqual([i["title"] for i in issues], ["PlateUp!"])
        self.assertIn("403", issues[0]["reason"])
        self.assertEqual(calls, ["https://store.epicgames.com/p/plateup-a99631?lang=en-US"])

    def test_capture_has_nested_price_and_ambiguous_catalog_identity(self):
        active, future = self.payload["data"]["Catalog"]["searchStore"]["elements"]
        self.assertEqual(active["items"], future["items"])
        self.assertNotEqual(active["id"], future["id"])
        self.assertEqual(active["price"]["totalPrice"]["originalPrice"], 0)
        html = (ROOT / "plateup.html").read_text()
        outer = json.loads(html.split(">", 1)[1].split("</script>")[0])["offers"]
        self.assertEqual(outer["@type"], "AggregateOffer")
        self.assertEqual(outer["offers"][0]["price"], 0)
        self.assertIn("was $19.99", html)

    def test_expired_capture_never_returns_as_active(self):
        offers, _ = active_offers(self.payload, utc_date("2026-12-19T16:00:00Z"))
        self.assertEqual(offers, [])

    def test_mismatched_nested_product_cannot_verify(self):
        body = (ROOT / "plateup.html").read_bytes().replace(b"PlateUp!", b"Different game")
        offers, issues = active_offers(self.payload, self.now,
                                       fetch_product=lambda url: SimpleNamespace(url=url, body=body))
        self.assertFalse(offers)
        self.assertTrue(issues)
