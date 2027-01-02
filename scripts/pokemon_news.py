"""Bounded, official US Pokémon news collection for the public dispatch.

Only publisher-owned listing/article URLs are fetched. Article metadata, not
listing order or modification dates, determines freshness. No browser, external
service, challenge bypass, or product/price inference is used.
"""

import datetime as dt
import re
from html.parser import HTMLParser
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

NEWS_URL = "https://www.pokemon.com/us/news"
MAX_ARTICLES = 12
MAX_BYTES = 2_000_000
TOTAL_SECONDS = 90
REQUEST_SECONDS = 12
ARTICLE_PATH = re.compile(r"/us/news/[a-z0-9]+(?:-[a-z0-9]+)*/?")
DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")
# The US news metadata sometimes provides only a date. Eastern midnight is
# a conservative US day-start bound for the existing age filter, not a
# reported publication time. Keep the publisher's date for display.
US_DAY_START = ZoneInfo("America/New_York")


class NewsSourceError(ValueError):
    pass


class NewsAccessError(NewsSourceError):
    pass


def article_url(value, base=NEWS_URL):
    """Allow only US news detail pages on the exact publisher host."""
    try:
        parts = urlsplit(urljoin(base, value))
        if (parts.scheme != "https" or parts.netloc != "www.pokemon.com"
                or not ARTICLE_PATH.fullmatch(parts.path)):
            return None
        return "https://www.pokemon.com" + parts.path.rstrip("/")
    except (TypeError, ValueError):
        return None


class SamePageRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Only a same-page slash/canonical normalization is allowed. Never
        # follow a redirect to an interstitial, different host or article.
        old = req.full_url.rstrip("/")
        if newurl.rstrip("/") != old:
            raise NewsAccessError("Unexpected publisher redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_page(url, timeout):
    if url != NEWS_URL and url != article_url(url):
        raise NewsSourceError("Unexpected publisher URL")
    req = Request(url, headers={
        "User-Agent": "SideQuestDispatch/1.0 (public news collection)",
        "Accept": "text/html",
    })
    with build_opener(SamePageRedirect()).open(req, timeout=timeout) as response:
        if response.url.rstrip("/") != url.rstrip("/"):
            raise NewsAccessError("Unexpected publisher response URL")
        if "text/html" not in response.headers.get("Content-Type", "").lower():
            raise NewsSourceError("Publisher response is not HTML")
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise NewsSourceError("Publisher HTML exceeds byte limit")
        return data.decode("utf-8", errors="replace")


class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.meta = {}
        self.canonical = []
        self.title_parts = []
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self.links.append(a["href"])
        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            value = (a.get("content") or "").strip()
            if key and value:
                self.meta.setdefault(key, set()).add(value)
        if tag == "link" and "canonical" in (a.get("rel") or "").lower().split():
            if a.get("href"):
                self.canonical.append(a["href"])
        if tag == "title":
            self.in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)

    @property
    def title(self):
        return " ".join(" ".join(self.title_parts).split())

    def value(self, key):
        values = self.meta.get(key, set())
        if len(values) > 1:
            raise NewsSourceError(f"Conflicting {key} metadata")
        return next(iter(values), "")


def parse_page(html):
    page = Page()
    page.feed(html)
    page.close()
    # A normal site page may contain security scripts. Only reject an actual
    # interstitial/title, not the mere presence of script references.
    if not page.title or page.title.casefold() in {"pokemon.com", "www.pokemon.com"} or any(marker in page.title.casefold() for marker in (
        "access denied", "request blocked", "pardon our interruption",
        "just a moment", "captcha",
    )):
        raise NewsAccessError("Publisher returned an inaccessible/interstitial page")
    return page


def listing_links(html):
    page = parse_page(html)
    if "latest news" not in page.title.casefold():
        raise NewsSourceError("Unexpected Pokémon news listing title")
    links = list(dict.fromkeys(url for link in page.links if (url := article_url(link))))
    if not links:
        raise NewsSourceError("No usable official news links in listing")
    return links


def parse_article(html, url, source):
    page = parse_page(html)
    if page.canonical and any(article_url(link, url) != url for link in page.canonical):
        raise NewsSourceError("Article canonical URL does not match selected news link")
    title = page.value("og:title")
    if not title or title.casefold() in {"pokemon.com", "latest news | pokemon.com"}:
        raise NewsSourceError("Missing article title")
    raw_date = page.value("pkm-publish-date")
    if not raw_date:
        raise NewsSourceError("Missing publisher publication date")
    try:
        if DATE_ONLY.fullmatch(raw_date):
            day = dt.date.fromisoformat(raw_date)
            published = dt.datetime.combine(day, dt.time.min, tzinfo=US_DAY_START).astimezone(dt.timezone.utc)
            date_precision = "day"
        else:
            stamp = dt.datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError("Naive timestamp")
            published = stamp.astimezone(dt.timezone.utc)
            day = None
            date_precision = "timestamp"
    except ValueError as error:
        raise NewsSourceError("Invalid publisher publication date") from error
    description = page.value("description") or page.value("og:description")
    result = {
        "title": title, "url": url, "published": published, "description": description,
        "source": source, "date_precision": date_precision,
    }
    if day is not None:
        result["publication_date"] = day.isoformat()
    return result


def collect(source, url, *, fetch=fetch_page, clock=monotonic):
    """Return verified records plus explicit partial/failed coverage details."""
    if url != NEWS_URL:
        raise NewsSourceError("Unsupported Pokémon news listing URL")
    deadline = clock() + TOTAL_SECONDS
    links = listing_links(fetch(url, REQUEST_SECONDS))
    records, errors = [], []
    attempted = 0
    for article in links[:MAX_ARTICLES]:
        remaining = deadline - clock()
        if remaining <= 0:
            break
        attempted += 1
        try:
            records.append(parse_article(fetch(article, min(REQUEST_SECONDS, remaining)), article, source))
        except HTTPError as error:
            errors.append(f"{article}: HTTP {error.code}")
            if error.code in (403, 429):
                break  # Stop immediately on explicit access/rate restrictions.
        except NewsAccessError as error:
            errors.append(f"{article}: {error}")
            break
        except (NewsSourceError, OSError, ValueError) as error:
            errors.append(f"{article}: {type(error).__name__}: {error}")
    # Any unattempted links mean the listing coverage is partial, not empty.
    unattempted = len(links) - attempted
    if unattempted:
        errors.append(f"{unattempted} news links not attempted (request/time/access limit)")
    report = {
        "status": "ok" if not errors else ("degraded" if records else "failed"),
        "discovered": len(links), "attempted": attempted, "usable": len(records),
        "failed": attempted - len(records), "not_attempted": unattempted,
        "errors": errors,
    }
    return records, report
