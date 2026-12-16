import io
import json
import unittest
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError

from research.epic_diagnostics import LANDING, EPIC_STORE, EPIC_URL, diagnose, exact_slug, probe
from research.http import Response

FIXTURES = Path(__file__).with_name("fixtures") / "phase1c"
NOW = datetime(2026, 12, 15, 18, tzinfo=timezone.utc)
PDP = "https://store.epicgames.com/p/skull-and-bones--deluxe-edition?lang=en-US"
SLUG = "skull-and-bones--deluxe-edition"


class FakeFetch:
    def __init__(self, *, product_status=200, landing_status=200, feed_status=200,
                 feed_payload=None, landing_html=None, product_html=None):
        self.calls = []
        self.statuses = {EPIC_URL: feed_status, LANDING: landing_status, PDP: product_status}
        self.data = {
            EPIC_URL: feed_payload if feed_payload is not None else (FIXTURES / "epic-vault-dec15.json").read_bytes(),
            LANDING: landing_html or f'<a href="/en-US/p/{SLUG}">Game</a>'.encode(),
            PDP: product_html or (FIXTURES / "epic-product-dec15.html").read_bytes(),
        }

    def __call__(self, url, **kwargs):
        self.calls.append(url)
        status = self.statuses[url]
        result = "http_ok" if status == 200 else "access_denied" if status == 403 else "rate_limited"
        return {"requested_url": url, "http_status": status, "result": result}, (
            Response(self.data[url], url, 1) if status == 200 else None)


class EpicDiagnosticTests(unittest.TestCase):
    def test_403_remains_unknown_despite_official_landing_link(self):
        fetch = FakeFetch(product_status=403)
        report = diagnose(NOW, fetch=fetch)
        self.assertEqual(fetch.calls, [EPIC_URL, LANDING, PDP])
        self.assertEqual(report["outcome"], "verification_incomplete")
        self.assertEqual(report["feed_eligible_offers"], [])
        self.assertIn("403", report["unresolved_offers"][0]["reason"])
        self.assertEqual(report["landing_evidence"]["exact_offer_links"], [SLUG])
        self.assertEqual(report["landing_evidence"]["verification"], "not_established")
        self.assertEqual(report["product_checks"], [{"slug": SLUG, "verification": "not_corroborated"}])

    def test_live_slug_is_discovered_and_official_product_evidence_corroborates(self):
        report = diagnose(NOW, fetch=FakeFetch())
        self.assertEqual(report["outcome"], "official_product_corroborated")
        self.assertEqual(report["feed_eligible_offers"][0]["deadline"], "2026-12-17T16:00:00Z")
        self.assertEqual(report["product_checks"], [{"slug": SLUG, "verification": "corroborated"}])
        self.assertNotIn("<html", json.dumps(report))

    def test_landing_rate_limit_stops_product_probe(self):
        fetch = FakeFetch(landing_status=429)
        result = diagnose(NOW, fetch=fetch)
        self.assertEqual(fetch.calls, [EPIC_URL, LANDING])
        self.assertEqual(result["outcome"], "verification_incomplete")
        self.assertEqual(result["product_checks"], [{"slug": SLUG, "verification": "skipped"}])

    def test_missing_feed_is_inconclusive_no_hardcoded_game(self):
        fetch = FakeFetch(feed_status=403)
        report = diagnose(NOW, fetch=fetch)
        self.assertEqual(fetch.calls, [EPIC_URL, LANDING])
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["product_checks"], [])

    def test_a_200_product_response_without_evidence_is_not_verified(self):
        fetch = FakeFetch(product_html=b"<html><title>Access denied</title></html>")
        report = diagnose(NOW, fetch=fetch)
        self.assertEqual(report["outcome"], "verification_incomplete")
        self.assertEqual(report["feed_eligible_offers"], [])

    def test_malformed_feed_is_inconclusive(self):
        report = diagnose(NOW, fetch=FakeFetch(feed_payload=b'{}'))
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["product_checks"], [])

    def test_exact_slug_rejects_other_hosts_and_nonproduct_pages(self):
        for url in ("https://example.com/p/game", "https://store.epicgames.com/free-games",
                    "https://store.epicgames.com:999/p/game", "https://[bad"):
            self.assertIsNone(exact_slug(url))
        self.assertEqual(exact_slug(PDP), SLUG)

    def test_transport_records_403_without_error_body_or_query_token(self):
        seen = []
        class Refused:
            def open(self, request, timeout):
                seen.append(request)
                headers = Message()
                headers["Content-Type"] = "text/html"
                headers["Set-Cookie"] = "private-cookie"
                raise HTTPError(PDP + "&token=do-not-log", 403, "forbidden", headers, io.BytesIO(b"PRIVATE"))
        meta, response = probe(PDP, hosts={EPIC_STORE}, accept="text/html",
                               opener_factory=lambda _: Refused())
        self.assertIsNone(response)
        self.assertEqual(meta["http_status"], 403)
        self.assertEqual(meta["result"], "access_denied")
        self.assertEqual(len(seen), 1)
        self.assertNotIn("PRIVATE", json.dumps(meta))
        self.assertNotIn("do-not-log", json.dumps(meta))
        self.assertNotIn("private-cookie", json.dumps(meta))
        self.assertIsNone(seen[0].get_header("Authorization"))


if __name__ == "__main__":
    unittest.main()
