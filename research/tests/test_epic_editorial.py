"""Offline research-to-editorial replay for US Epic promotions."""
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from research import epic_editorial as epic, gaming
from research.editorial_handoff import prepare
from research.verification import verify
from test_collection import FixtureClient, fixture
from test_verification import GAME_URL, NOW, SCHEDULE, TCG_URL, inputs


class EpicEditorialTests(unittest.TestCase):
    def test_vault_catalog_only(self):
        now = datetime.fromisoformat("2026-12-18T20:31:10Z")
        catalog = fixture("phase1d/epic-us-dec18.json")
        client = FixtureClient(catalog)
        with patch("research.gaming.datetime") as clock:
            clock.now.return_value = now
            records, health = gaming.collect_epic(client)
        self.assertEqual(len(records), 1)
        snapshot = {"run_id": 1, "collected_at": now.isoformat(), "previously_seen_urls": [], "articles": records}
        health.update(new=1, previously_seen=0)
        report = {"run_id": 1, "snapshot_run_id": 1, "sources": [health]}
        good = verify(snapshot, report, client, now)
        receipt, body = prepare(snapshot, report, good, 101, [], now)
        self.assertIn(r"PlateUp\!", body)
        self.assertIn("Dec 19, 2026 at 10:00 AM CST", body)
        self.assertIn("Subscription requirement unconfirmed", body)
        self.assertEqual(prepare(snapshot, report, good, 102, [receipt], now)[1], "")
        self.assertEqual(client.urls, [gaming.EPIC_URL])
        self.assertIn(gaming.EPIC_URL, body)

    def test_conflicting_title_leaves_other_sources_available(self):
        snapshot, report = inputs()
        snapshot["articles"][1]["title"] = "Other"
        result = verify(snapshot, report, FixtureClient(SCHEDULE), NOW)
        receipt, body = prepare(snapshot, report, result, 101, [], NOW)
        self.assertNotIn(GAME_URL, receipt["included"])
        self.assertNotIn(GAME_URL, body)
        self.assertIn(TCG_URL, body)
        self.assertIn("1 pending", body)

    def test_invalid_catalog_evidence_cannot_supply_a_free_claim(self):
        for change in ({"currency": "EUR"}, {"price_cents": 10}, {"price_cents": False},
                       {"evidence_url": "https://example.com/"}):
            snapshot, report = inputs()
            report["sources"][1]["catalog_offers"][0].update(change)
            result = verify(snapshot, report, FixtureClient(SCHEDULE), NOW)
            receipt, body = prepare(snapshot, report, result, 101, [], NOW)
            self.assertNotIn(GAME_URL, receipt["included"])
            self.assertNotIn(GAME_URL, body)

    def test_staleness_and_invalid_price(self):
        snapshot, report = inputs()
        result = verify(snapshot, report, FixtureClient(SCHEDULE), NOW)
        game = snapshot["articles"][1]
        self.assertEqual(epic.eligibility(game, result, NOW + timedelta(hours=30)), "stale")
        self.assertEqual(epic.eligibility(game, result, NOW + timedelta(days=8)), "expired")
        result["articles"][GAME_URL]["claims"]["current_price"]["value"]["amount_cents"] = 10
        self.assertEqual(epic.eligibility(game, result, NOW), "pending")

    def test_empty_requires_validated_catalog_and_fresh_collection(self):
        for paging, expected in [(b'', "unavailable"), (b',"paging":{"total":1}', "unavailable"),
                                 (b',"paging":{"total":0}', "confirmed_empty")]:
            data = b'{"data":{"Catalog":{"searchStore":{"elements":[]' + paging + b'}}}}'
            records, source = gaming.collect_epic(FixtureClient(data))
            check = {"collected_at": NOW.isoformat()}
            self.assertEqual(epic.coverage(source, records, check, NOW)["status"], expected)
        self.assertEqual(epic.coverage(source, [], check, NOW + timedelta(hours=30))["status"], "stale")
