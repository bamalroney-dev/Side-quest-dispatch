import json
import unittest
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from scripts.sync_epic_free_games import refresh, save

NOW = datetime.fromisoformat("2026-12-18T20:31:10Z")
ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "research/tests/fixtures/phase1d/epic-us-dec18.json"


def denied(url):
    raise PermissionError("HTTP 403 secret-detail")


def outage():
    raise HTTPError("https://example.org", 500, "internal", {}, None)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(FIXTURE.read_text())
        self.store = self.data["data"]["Catalog"]["searchStore"]
        self.items = self.store["elements"]
        game = deepcopy(self.items[0])
        game.update(title="Standard", productSlug="standard", offerType="BASE_GAME",
                    isCodeRedemptionOnly=False, categories=[])
        game["price"]["totalPrice"]["originalPrice"] = 1000
        self.game = game
        self.items[:] = [game]
        self.good = self.check()
        self.assertEqual(self.good["status"], "complete")
        self.assertEqual(len(self.good["offers"]), 1)

    def check(self, previous=None, now=NOW):
        return refresh(now, previous, catalog_fetch=lambda: self.data, product_fetch=denied)

    def test_repeated_outages_do_not_refresh_cache(self):
        old = self.good
        for hours in (1, 2, 20):
            old = refresh(NOW + timedelta(hours=hours), old, catalog_fetch=outage)
            self.assertEqual(old["lastComplete"], self.good["lastComplete"])
            self.assertEqual(old["checkedAt"], self.good["checkedAt"])
            self.assertEqual(old["diagnostics"]["error"], "catalog_http_500")
            self.assertEqual(len(old["offers"]), int(hours < 20))

    def test_legacy_and_stale(self):
        old = {"checkedAt": self.good["checkedAt"], "offers": self.good["offers"]}
        old["offers"][0]["deadline"] = "2026-12-25T16:00:00Z"
        self.assertEqual(refresh(NOW, old, catalog_fetch=outage)["offers"], old["offers"])
        stale = refresh(NOW + timedelta(hours=30), old, catalog_fetch=outage)
        self.assertEqual(stale["offers"], [])
        self.assertEqual(stale["lastComplete"], old)

    def test_legacy_empty_is_unknown_during_outage(self):
        old = {"checkedAt": self.good["checkedAt"], "offers": []}
        for previous in (old, None):
            result = refresh(NOW, previous, catalog_fetch=outage)
            self.assertEqual(result["status"], "unavailable")
            self.assertIsNone(result["checkedAt"])

    def test_partial_preserves_checkpoint_and_recovers(self):
        self.items.append(json.loads(FIXTURE.read_text())["data"]["Catalog"]["searchStore"]["elements"][0])
        self.game.update(title="New", productSlug="new")
        partial = self.check(self.good, NOW + timedelta(hours=1))
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["verifiedThisAttempt"][0]["title"], "New")
        self.assertEqual(partial["offers"][0]["title"], "Standard")
        self.assertEqual(partial["pendingVerification"][0]["reason"], "product_access_denied")
        self.assertNotIn("secret-detail", json.dumps(partial))
        self.items.pop()
        latest = self.check(partial, NOW + timedelta(hours=2))
        self.assertEqual(latest["status"], "complete")
        self.assertEqual(latest["offers"][0]["title"], "New")
        self.assertEqual(latest["pendingVerification"], [])

    def test_malformed_or_truncated_preserves_history(self):
        for data in ({}, {"errors": ["oops"], **self.data}, None):
            result = refresh(NOW, self.good, catalog_fetch=lambda: data)
            self.assertEqual(result["status"], "unavailable")
            self.assertEqual(result["offers"], self.good["offers"])
        self.store["paging"] = {"total": 2}
        self.assertEqual(self.check(self.good)["status"], "unavailable")
        del self.store["paging"]
        self.game["promotions"] = {}
        self.assertEqual(self.check(self.good)["status"], "unavailable")

    def test_confirmed_empty_clears_previous(self):
        self.items.clear()
        self.assertEqual(self.check(self.good)["status"], "unavailable")
        self.store["paging"] = {"total": 0}
        empty = self.check(self.good)
        self.assertEqual(empty["status"], "confirmed_empty")
        self.assertEqual(empty["offers"], [])
        self.assertEqual(refresh(NOW, empty, catalog_fetch=outage)["offers"], [])

    def test_atomic_write_failure(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            save(path, self.good)
            with patch.object(Path, "replace", side_effect=OSError), self.assertRaises(OSError):
                save(path, {})
            self.assertEqual(json.loads(path.read_text()), self.good)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_denied_product_alone_never_reports_empty(self):
        data = json.loads(FIXTURE.read_text())
        result = refresh(NOW, self.good, catalog_fetch=lambda: data, product_fetch=denied)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["diagnostics"]["verified"], 0)
        self.assertEqual(result["diagnostics"]["cached"], 1)
        self.assertEqual(result["pendingVerification"][0]["title"], "PlateUp!")
