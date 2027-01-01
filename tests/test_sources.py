import datetime as dt
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_dispatch as d
from source_registry import FEEDS, RESEARCH_TARGETS

class SourceTests(unittest.TestCase):
    def test_registry_urls_https(self):
        for entries in FEEDS.values():
            for name, url in entries:
                self.assertTrue(name)
                self.assertTrue(url.startswith("https://"))
    def test_research_targets_not_treated_as_feeds(self):
        self.assertFalse(set(RESEARCH_TARGETS) & set(FEEDS))
    def test_date_parsing(self):
        self.assertEqual(d.parse_date("Mon, 19 Oct 2026 12:00:00 GMT"), dt.datetime(2026,10,19,12,tzinfo=dt.timezone.utc))
    def test_rss_parsing(self):
        xml=b"""<rss><channel><item><title>New event</title><link>https://example.org/news</link><pubDate>Mon, 19 Oct 2026 12:00:00 GMT</pubDate><description>Fresh update</description></item></channel></rss>"""
        class Response:
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def read(self,*args): return xml
        with patch.object(d.urllib.request, "urlopen", return_value=Response()):
            items=d.read_feed("Test", "https://example.org/feed")
        self.assertEqual(len(items),1)
        self.assertEqual(items[0]["title"],"New event")
    def test_large_complete_feed_is_parsed_without_old_truncation(self):
        # Mimic Disney Parks Blog's large content:encoded CDATA section.
        xml = (
            b'<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><item>'
            b'<title>New event</title><link>https://example.org/news</link>'
            b'<pubDate>Mon, 19 Oct 2026 12:00:00 GMT</pubDate>'
            b'<description>Fresh update</description><content:encoded><![CDATA['
            + b'x' * 2_069_750
            + b']]></content:encoded></item></channel></rss>'
        )
        with patch.object(d.urllib.request, "urlopen", return_value=io.BytesIO(xml)):
            items = d.read_feed("Test", "https://example.org/feed")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["description"], "Fresh update")

    def test_exact_limit_is_accepted(self):
        xml = b"<rss><channel/></rss>"
        with (patch.object(d, "MAX_FEED_BYTES", len(xml)),
              patch.object(d.urllib.request, "urlopen", return_value=io.BytesIO(xml))):
            self.assertEqual(d.read_feed("Test", "https://example.org/feed"), [])

    def test_oversized_response_has_explicit_error_and_no_xml_parse(self):
        with (patch.object(d.urllib.request, "urlopen",
                           return_value=io.BytesIO(b"x" * (d.MAX_FEED_BYTES + 1))),
              patch.object(d.ET, "fromstring") as parse):
            with self.assertRaisesRegex(d.FeedTooLargeError, "8,000,000 byte download limit"):
                d.read_feed("Test", "https://example.org/feed")
            parse.assert_not_called()

    def test_duplicate_normalization(self):
        self.assertEqual(d.story_key("https://example.org/post?utm_source=mail"), d.story_key("https://example.org/post/"))
if __name__=="__main__": unittest.main()
