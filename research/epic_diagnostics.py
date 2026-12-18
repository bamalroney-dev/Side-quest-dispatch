"""Read-only experiment: can official Epic endpoints corroborate a current offer?

Run as a module. Reports are separate from research-data and are never an input
to publishing, history, or Notion. A successful diagnostic is not a verified offer.
"""
import argparse
import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, build_opener

from research.http import Response, SourceRedirects, allowed
from scripts.epic_offers import (
    EPIC_STORE, EPIC_URL, MAX_PRODUCT_CHECKS, SLUG,
    ProductEvidence, active_offers, confirm_product, utc_date,
)

LANDING = f"https://{EPIC_STORE}/en-US/free-games"
PROMOTIONS_HOST = urlsplit(EPIC_URL).hostname
MAX_BYTES = 4_000_000
TIMEOUT = 12


def safe_url(url):
    """Keep only public host/path in redirect diagnostics; never log query tokens."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.hostname}{parts.path}"[:300]


class DiagnosticRedirects(SourceRedirects):
    max_redirections = 3

    def __init__(self, hosts, trace):
        super().__init__(hosts)
        self.trace = trace

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.trace.append({"status": code, "target": safe_url(newurl)})
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def probe(url, *, hosts, accept, opener_factory=build_opener):
    """One ordinary HTTPS GET; no retries, cookies, auth, or access-workarounds."""
    checked = datetime.now(timezone.utc)
    start = monotonic()
    redirects = []
    meta = {"requested_url": url, "checked_at": checked.isoformat(),
            "http_status": None, "final_url": None, "redirects": redirects,
            "content_type": None, "bytes": 0, "result": "unavailable"}
    response = None
    try:
        if not allowed(url, hosts):
            raise ValueError("URL outside configured Epic host")
        opener = opener_factory(DiagnosticRedirects(hosts, redirects))
        request = Request(url, headers={
            "User-Agent": "SideQuestDispatch/1.0 (research collection)",
            "Accept": accept,
        })
        with opener.open(request, timeout=TIMEOUT) as raw:
            meta.update(http_status=raw.status, final_url=safe_url(raw.geturl()),
                        content_type=raw.headers.get_content_type())
            if not allowed(raw.geturl(), hosts):
                raise ValueError("Unexpected final host")
            data = raw.read(MAX_BYTES + 1)
            meta["bytes"] = len(data)
            if len(data) > MAX_BYTES:
                raise ValueError("Response exceeds byte limit")
            if raw.status == 200:
                meta["result"] = "http_ok"
                response = Response(data, raw.geturl(), 1)
            else:
                meta["result"] = "http_error"
    except HTTPError as exc:
        meta.update(http_status=exc.code, final_url=safe_url(exc.geturl()),
                    result="access_denied" if exc.code in (401, 403) else
                    "rate_limited" if exc.code == 429 else "http_error")
        if exc.headers:
            meta["content_type"] = exc.headers.get_content_type()
            retry_after = exc.headers.get("Retry-After", "")
            if retry_after.isascii() and retry_after.isdigit():
                meta["retry_after_seconds"] = int(retry_after[:8])
        exc.close()
    except (URLError, OSError, ValueError, HTTPException) as exc:
        # Exception text may include environment or proxy details; keep only its type.
        meta.update(result="transport_or_policy_error", error_type=type(exc).__name__)
    meta["duration_seconds"] = round(monotonic() - start, 3)
    return meta, response


def exact_slug(url):
    try:
        if not allowed(url, {EPIC_STORE}):
            return None
        match = re.fullmatch(r"/(?:en-US/)?p/([a-z0-9][a-z0-9-]*)/?", urlsplit(url).path)
        return match[1] if match else None
    except ValueError:
        return None


class LandingEvidence(HTMLParser):
    def __init__(self, url):
        super().__init__()
        self.url = url
        self.links = set()

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                try:
                    slug = exact_slug(urljoin(self.url, href))
                except ValueError:
                    slug = None
                if slug:
                    self.links.add(slug)


def inspect_landing(response, slugs):
    parser = LandingEvidence(response.url)
    doc = response.body.decode("utf-8", errors="replace")
    parser.feed(doc)
    parser.close()
    structured = ProductEvidence()
    structured.feed(doc)
    structured.close()
    matching_structured = []
    for product in structured.products:
        slug = exact_slug(str(product.get("url", "")))
        if slug not in slugs:
            continue
        offer = product.get("offers")
        if not isinstance(offer, dict):
            offer = {}
        matching_structured.append({
            "slug": slug,
            "has_usd_zero_price": offer.get("priceCurrency") == "USD" and type(offer.get("price")) in (int, float) and offer["price"] == 0,
            "has_deadline": bool(offer.get("priceValidUntil")),
            "includes_base_game": bool(re.search(r"\bincludes (?:the )?base game\b", str(product.get("description", "")), re.I)),
        })
    # A matching link or hydration mention is discovery, not a claimable promotion.
    return {
        "exact_offer_links": sorted(set(slugs) & parser.links),
        "offer_slugs_mentioned": sorted(slug for slug in slugs if slug in doc),
        "product_jsonld_count": len(structured.products),
        "matching_structured_products": matching_structured,
        "verification": "not_established",
    }


def diagnose(now, *, fetch=probe):
    report = {"schema_version": 1, "purpose": "review_only_epic_endpoint_diagnostic",
              "checked_at": now.isoformat(), "market": "US", "endpoints": [],
              "feed_eligible_offers": [], "unresolved_offers": [], "feed_item_count": None,
              "product_checks": [], "landing_evidence": None,
              "outcome": "inconclusive", "notes": []}
    feed_meta, feed = fetch(EPIC_URL, hosts={PROMOTIONS_HOST}, accept="application/json")
    report["endpoints"].append({"kind": "promotions_feed", **feed_meta})
    landing_meta, landing = fetch(LANDING, hosts={EPIC_STORE}, accept="text/html")
    report["endpoints"].append({"kind": "free_games_landing", **landing_meta})

    checks = {}
    requested_slugs = set()
    store_blocked = landing_meta.get("http_status") == 429

    def fetch_product(url):
        nonlocal store_blocked
        slug = exact_slug(url)
        if slug is None or not SLUG.fullmatch(slug):
            raise ValueError("Noncanonical product URL")
        requested_slugs.add(slug)
        if slug not in checks:
            if store_blocked or len(checks) >= MAX_PRODUCT_CHECKS:
                raise ValueError("Product check skipped: store access unavailable or diagnostic budget")
            meta, result = fetch(url, hosts={EPIC_STORE}, accept="text/html")
            report["endpoints"].append({"kind": "product_page", **meta})
            checks[slug] = (meta, result)
            if meta.get("http_status") in (401, 403, 429):
                # Never try alternate product URLs or repeat a refused request.
                store_blocked = True
        meta, result = checks[slug]
        if result is None:
            raise ValueError(f"Official product endpoint unavailable: {meta['result']} ({meta['http_status']})")
        return result

    if feed is not None:
        try:
            payload = json.loads(feed.body)
            offers, issues = active_offers(payload, now, fetch_product=fetch_product)
            report["feed_item_count"] = len(payload["data"]["Catalog"]["searchStore"]["elements"])
        except (ValueError, TypeError, AttributeError, KeyError):
            report["notes"].append("Promotions response did not satisfy the expected catalog contract.")
        else:
            report["feed_eligible_offers"] = [
                {"title": offer["title"], "claim_url": offer["claimUrl"],
                 "deadline": offer["deadline"], "evidence_url": offer["evidence_url"]}
                for offer in offers
            ]
            report["unresolved_offers"] = issues
            # Also test a current standard base game if discovered, so normal and
            # vault-shaped offers can be compared without hardcoding a game name.
            for offer in offers:
                slug = exact_slug(offer["claimUrl"])
                if not slug:
                    continue
                if offer["evidence_url"] != EPIC_URL:
                    report["product_checks"].append({"slug": slug, "verification": "corroborated"})
                    continue
                try:
                    product = fetch_product(f"https://{EPIC_STORE}/p/{slug}?lang=en-US")
                    confirm_product(product, slug, offer["title"], utc_date(offer["deadline"]), edition=False)
                except (ValueError, TypeError, AttributeError, KeyError):
                    report["product_checks"].append({"slug": slug, "verification": "not_corroborated"})
                else:
                    report["product_checks"].append({"slug": slug, "verification": "corroborated"})
            confirmed = {item["slug"] for item in report["product_checks"] if item["verification"] == "corroborated"}
            for slug in sorted(requested_slugs):
                if slug not in {item["slug"] for item in report["product_checks"]}:
                    report["product_checks"].append({"slug": slug, "verification": "not_corroborated" if slug in checks else "skipped"})
            if confirmed and not issues and len(confirmed) == len(offers):
                report["outcome"] = "official_product_corroborated"
            elif issues or offers:
                report["outcome"] = "verification_incomplete"
            else:
                report["outcome"] = "no_active_eligible_feed_offers"
                report["notes"].append("No current eligible candidate was available to exercise an exact product page.")
    else:
        report["notes"].append("Feed unavailable; no dynamic product identity can be selected.")

    slugs = requested_slugs | {exact_slug(item["claim_url"]) for item in report["feed_eligible_offers"]}
    if landing is not None:
        report["landing_evidence"] = inspect_landing(landing, slugs - {None})
    report["notes"].append(
        "A reachable landing page or matching link is not sufficient to verify exact offer price, content, and deadline."
    )
    report["notes"].append("No production writes, credentials, bypass attempts or raw HTML in this report.")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = diagnose(datetime.now(timezone.utc))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(result, ensure_ascii=True, indent=2) + "\n"
    args.output.write_text(serialized, encoding="utf-8")
    print(serialized, end="")
    # A 403, 429, or incomplete verification is a diagnostic finding, not a
    # script execution failure. Only an actual diagnostic crash fails this job.


if __name__ == "__main__":
    main()
