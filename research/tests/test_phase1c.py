import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from research import gaming
from research.briefing import draft
from research.editorial_handoff import prepare
from research.execution import collect_all
from research.http import FetchError, Response
from research.storage import record_run
from scripts.epic_offers import active_offers
from scripts.pokemon_tcg_discovery import schedule_candidates
from scripts.sync_epic_free_games import current_offers

F = Path(__file__).with_name("fixtures") / "phase1c"
NOW = datetime(2026, 12, 15, 18, tzinfo=timezone.utc)
PDP = "https://store.epicgames.com/p/skull-and-bones--deluxe-edition?lang=en-US"
LEGACY = "https://press.pokemon.com/en/releases/MEDIA-ALERT-Z-Mega-Evolution-Pokemon-to-Debut-in-New-Pokemon-Trading-C"
NEW = LEGACY.replace("press.pokemon.com/en/releases/", "pokemon.gamespress.com/")


def read(name):
    return (F / name).read_bytes()


class Client:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response if isinstance(response, Response) else Response(response, url, 1)


def batch(source, status, records=()):
    return list(records), {"source": source, "status": status, "method": "website",
                           "checks": [], "attempted": True, "duration_seconds": 1}


class Phase1CTests(unittest.TestCase):
    def test_migrated_hub_and_newsroom_exclude_assets_navigation_and_locale(self):
        records, health = gaming.collect_pokemon(Client([read("pokemon-hub.html"), read("pokemon-newsroom.html")]))
        self.assertEqual(health["status"], "ok")
        self.assertEqual(len(records), 2)
        self.assertEqual(records[1]["canonical_url"], NEW)

    def test_challenge_and_redirect_are_not_silently_empty(self):
        redirected = Response(read("pokemon-press-redirect.html"),
                              "https://press.pokemon.com/en/User/ExternalRedirect", 1)
        client = Client([read("pokemon-challenge.html"), redirected, read("pokemon-schedule.html")])
        with patch("research.gaming.datetime", wraps=datetime) as dt:
            dt.now.return_value = NOW
            records, health = gaming.collect_pokemon(client)
        self.assertEqual(health["status"], "degraded")
        self.assertEqual(health["coverage"], "partial")
        self.assertIn("access challenge", health["checks"][0]["error"])
        self.assertIn("interstitial", health["checks"][1]["error"])
        self.assertEqual(health["checks"][2]["role"], "official_schedule_fallback")
        self.assertEqual(len(records), 1)
        self.assertIn("/en/products/", records[0]["canonical_url"])
        self.assertEqual(records[0]["review_status"], "needs_verification")

    def test_schedule_does_not_reintroduce_years_of_history(self):
        self.assertEqual(len(schedule_candidates(gaming.SCHEDULE_URL, read("pokemon-schedule.html").decode(), NOW.date())), 1)

    def test_vault_offer_requires_exact_full_game_store_evidence(self):
        payload = json.loads(read("epic-vault-dec15.json"))
        response = Response(read("epic-product-dec15.html"), PDP, 1)
        calls = []
        def product(url):
            calls.append(url)
            return response
        offers, issues = active_offers(payload, NOW, fetch_product=product)
        self.assertEqual(calls, [PDP])  # upcoming teaser not fetched or published
        self.assertEqual(issues, [])
        self.assertEqual(offers[0]["deadline"], "2026-12-17T16:00:00Z")
        self.assertFalse(offers[0]["subscriptionRequired"])
        self.assertEqual(current_offers(payload, NOW, product_fetch=product)[0]["claimUrl"], offers[0]["claimUrl"])
        for wrong in (response.body.replace(b"includes the base game", b"requires the base game"),
                      response.body.replace(b'"price":0', b'"price":9'),
                      response.body.replace(b"2026-12-17T16:00", b"2026-12-18T16:00")):
            offers, issues = active_offers(payload, NOW, fetch_product=lambda _: Response(wrong, PDP, 1))
            self.assertEqual(offers, [])
            self.assertTrue(issues)
            with self.assertRaisesRegex(ValueError, "snapshot unchanged"):
                current_offers(payload, NOW, product_fetch=lambda _: Response(wrong, PDP, 1))

    def test_epic_unknown_zero_is_a_failure_not_empty_success(self):
        client = Client([read("epic-vault-dec15.json"), FetchError("HTTP 503", 1, 503)])
        with patch("research.gaming.datetime", wraps=datetime) as dt:
            dt.now.return_value = NOW
            records, health = gaming.collect_epic(client)
        self.assertEqual(records, [])
        self.assertEqual(health["status"], "failed")
        self.assertEqual(health["coverage"], "unknown")
        self.assertIn("HTTP 503", health["coverage_issues"][0]["reason"])

    def test_source_recovery_only_retries_unhealthy_incident_sources(self):
        calls = []
        def run(source, seconds):
            calls.append((source, seconds))
            return batch(source, "failed" if source == gaming.POKEMON and len(calls) == 1 else "ok")
        results = collect_all(sources=[gaming.POKEMON, gaming.EPIC, gaming.OSRS], run=run, clock=lambda: 0)
        self.assertEqual([source for source, _ in calls], [gaming.POKEMON, gaming.EPIC, gaming.OSRS, gaming.POKEMON])
        self.assertEqual(results[0][1]["recovery"]["decision"], "replaced")
        self.assertEqual(results[0][1]["recovery"]["initial"]["status"], "failed")
        self.assertEqual(results[0][1]["status"], "ok")
        self.assertLessEqual(calls[-1][1], 45)

    def test_migration_retains_prior_history_and_notion_receipt(self):
        records, health = gaming.collect_pokemon(Client([read("pokemon-hub.html"), read("pokemon-newsroom.html")]))
        new = records[1]
        old = {**new, "canonical_url": LEGACY}
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            record_run(directory, NOW.isoformat(), [batch(gaming.POKEMON, "ok", [old])])
            record_run(directory, NOW.isoformat(), [batch(gaming.POKEMON, "ok", [new])])
            snapshot = json.loads((directory / "latest.json").read_text())
            report = json.loads((directory / "source-health.json").read_text())
            self.assertEqual(snapshot["previously_seen_urls"], [NEW])
            self.assertEqual(report["sources"][0]["new"], 0)
            with sqlite3.connect(directory / "history.sqlite3") as db:
                self.assertEqual(dict(db.execute("SELECT canonical_url, first_run_id FROM articles")), {LEGACY: 1, NEW: 1})
            verification = {"run_id": snapshot["run_id"], "collected_at": snapshot["collected_at"], "articles": {}}
            receipt, content = prepare(snapshot, report, verification, 2, [{"github_run_id": 1, "included": {LEGACY: {}}}], NOW)
            self.assertEqual(receipt["included"], {})
            self.assertEqual(content, "")
            report["sources"][0].update(status="degraded")
            self.assertIn("Coverage gap", draft(snapshot, report, verification, now=NOW))
