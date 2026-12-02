import unittest

from research.briefing import draft
from research.disney_food_blog import SOURCE as DFB
from research.editorial_handoff import prepare, receipt_from_markdown
from research.review_pr import render_edition
from research.verification import briefing_candidates

from test_verification import NOW, candidate, inputs

RUN = 46673566981
TITLES = ("Expansion construction", "New vacation ticket", "Fireworks show", "Disney pins")


def dfb_inputs():
    snapshot, report = inputs()
    report["sources"].append({"source": DFB, "status": "ok", "new": 20, "previously_seen": 0})
    articles = [candidate(DFB, f"https://www.disneyfoodblog.com/2026/12/01/example-{i}/",
                          f"{TITLES[i % 4]} {i}",
                          ) for i in range(20)]
    for article in articles:
        article.update(published_at="2026-12-01T12:00:00+00:00", summary="Example feed description.")
    snapshot["articles"].extend(articles)
    findings = {"run_id": snapshot["run_id"], "collected_at": snapshot["collected_at"], "articles": {}}
    return snapshot, report, findings, articles


class DisneyFoodBlogCoverageTests(unittest.TestCase):
    def test_all_20_are_in_briefing_and_receipt_and_selectable_for_review(self):
        snapshot, report, findings, articles = dfb_inputs()
        snapshot["articles"].append(articles[0].copy())
        rendered = draft(snapshot, report, findings, now=NOW)
        self.assertIn("20/20 new", rendered)
        self.assertIn("20/20 collected", rendered)
        self.assertNotIn("Coverage mismatch", rendered)
        self.assertIn("Article bodies have not been checked", rendered)
        for section in ("Major Disney news", "Vacation planning", "Entertainment", "Shopping"):
            self.assertIn(f"### {section}", rendered)
        for article in articles:
            self.assertEqual(rendered.count(article["canonical_url"]), 1)
            self.assertIn(article["title"], rendered)
        self.assertEqual(rendered.count("2026-12-01 UTC"), 20)
        self.assertEqual(rendered.count("Feed excerpt: Example feed description."), 20)
        receipt, archived = prepare(snapshot, report, findings, RUN, [], NOW)
        self.assertEqual(receipt, receipt_from_markdown(archived, RUN))
        self.assertTrue(all(article["canonical_url"] in receipt["included"] for article in articles))
        selected = articles[-1]["canonical_url"]
        _, _, edition = render_edition(snapshot, report, findings, receipt, RUN, [selected],
                                       "2026-12-02", NOW)
        self.assertIn(selected, edition)

    def test_archive_dedup_and_missing_originals_report_different_counts(self):
        snapshot, report, findings, articles = dfb_inputs()
        archived = articles[0]["canonical_url"]
        missing = articles[-1]["canonical_url"]
        snapshot["articles"] = [a for a in snapshot["articles"] if a["canonical_url"] != missing]
        previous = {"github_run_id": RUN - 1, "included": {archived: {}}}
        receipt, content = prepare(snapshot, report, findings, RUN, [previous], NOW)
        self.assertIn("19/20 new", content)
        self.assertIn("Coverage mismatch", content)
        self.assertIn("1 already covered in the archive", content)
        self.assertIn("**18** shown", content)
        self.assertNotIn(archived, receipt["included"])
        self.assertNotIn(missing, receipt["included"])

    def test_non_dfb_candidate_cap_is_unchanged(self):
        snapshot, report, _, _ = dfb_inputs()
        original = snapshot["articles"][0]
        for i in range(5):
            snapshot["articles"].append({**original,
                "canonical_url": f"https://www.pokemon.com/us/news/test-{i}"})
        groups = briefing_candidates(snapshot, report)
        self.assertEqual(len(groups[original["source"]]), 3)
        self.assertEqual(len(groups[DFB]), 20)
