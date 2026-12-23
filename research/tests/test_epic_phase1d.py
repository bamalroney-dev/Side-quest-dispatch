"""US promotions API eligibility, without product HTML."""
import json
import unittest
from copy import deepcopy
from test_collection import fixture
from scripts.epic_offers import active_offers, utc_date


class EpicRotation(unittest.TestCase):
    def setUp(self):
        self.payload = json.loads(fixture("phase1d/epic-us-dec18.json"))
        self.items = self.payload["data"]["Catalog"]["searchStore"]["elements"]
        self.now = utc_date("2026-12-18T20:31:10Z")

    def test_only_current_vault_item_and_exact_deadline(self):
        offers, issues = active_offers(self.payload, self.now)
        self.assertEqual(issues, [])
        self.assertEqual([o["title"] for o in offers], ["PlateUp!"])
        self.assertIsNone(offers[0]["subscriptionRequired"])
        self.assertEqual(active_offers(self.payload, utc_date(offers[0]["deadline"])), ([], []))

    def test_non_game_or_uncertain_entry_withheld(self):
        for kind in ("DLC", "TRIAL", "DEMO", "ADD_ON", "FREE_WEEKEND", "EDITION", "BUNDLE"):
            self.items[0]["offerType"] = kind
            self.assertFalse(active_offers(self.payload, self.now)[0])

    def test_missing_vault_evidence_or_unsafe_link(self):
        for change in ({"categories": []}, {"productSlug": "../invalid"}, {"title": "Mystery Game 9"}):
            data = deepcopy(self.payload)
            data["data"]["Catalog"]["searchStore"]["elements"][0].update(change)
            offers, issues = active_offers(data, self.now)
            self.assertFalse(offers)
            self.assertTrue(issues)

    def test_duplicate_identity_holds_both_listings(self):
        self.items.append(dict(self.items[0], title="Conflict"))
        offers, issues = active_offers(self.payload, self.now)
        self.assertFalse(offers)
        self.assertTrue(issues)

    def test_exclusions_override_vault_category(self):
        self.items[0]["categories"].append({"path": "games/dlc"})
        self.assertEqual(active_offers(self.payload, self.now), ([], []))
