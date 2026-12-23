"""Generate a review-only briefing from the current collection snapshot."""

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from scripts.editorial import timestamp

from .disney_food_blog import SOURCE as DFB
from . import epic_editorial as epic
from .http import HttpClient
from .storage import write_json
from .verification import briefing_candidates, verify


def markdown_text(text):
    return re.sub(r"([\\`*_\[\]<>#!|~])", r"\\\1", text)


def markdown_link(title, url):
    return f"[{markdown_text(title)}](<{quote(url, safe=':/?&=%;+$,@!~*-._')}>)"


def claim_lines(finding, now):
    claims = finding.get("claims", {})
    release = claims.get("release_date", {})
    price = claims.get("current_price", {})
    deadline = claims.get("claim_deadline", {})
    lines = []
    if release.get("status") == "verified":
        lines.append(f"Publisher release date {release['value']}. "
                     + markdown_link("Official schedule", release["evidence_url"]))
    if (deadline.get("status") == "verified" and price.get("status") == "verified"
            and timestamp(deadline["value"]) > now):
        cents = price["value"]["amount_cents"]
        lines.append(f"U.S. store price USD {cents // 100}.{cents % 100:02d} until {deadline['value']}. "
                     + markdown_link("Official offer data", price["evidence_url"]))
    return lines


DFB_SECTIONS = ("Major Disney news", "Vacation planning", "Entertainment", "Shopping")


def dfb_section(title):
    title = title.casefold()
    if re.search(r"\b(?:construction|expansion|announcements|hyperspace mountain|closure|refurbishment)\b", title):
        return DFB_SECTIONS[0]
    if re.search(r"disney\+|\b(?:fireworks|parade|oogie boogie bash|show|movie|sweepstakes)\b", title):
        return DFB_SECTIONS[2]
    if re.search(r"\b(?:merchandise|souvenirs?|amazon|target|t-shirt|shirts?|pins?|ears|discount code)\b", title):
        return DFB_SECTIONS[3]
    if re.search(r"\b(?:pass(?:es|holder)?|ticket|tickets|vacation|dining|restaurants?|resort|lodge|ordering|crud)\b", title):
        return DFB_SECTIONS[1]
    return DFB_SECTIONS[0]


def dfb_lines(all_articles, articles, source, previously_seen, archive):
    expected_new = source["new"]
    found_new = sum(article["canonical_url"] not in previously_seen for article in all_articles)
    expected_total = expected_new + source["previously_seen"]
    lines = [
        f"Coverage: **{found_new}/{expected_new} new** · "
        f"**{len(all_articles)}/{expected_total} collected** in the snapshot · "
        f"**{len(articles)}** shown in this review.", "",
    ]
    if found_new != expected_new or len(all_articles) != expected_total:
        lines.extend(["**Coverage mismatch:** The source-health counts do not match the unique "
                      "article URLs recovered from the snapshot.", ""])
    if archive and len(articles) != len(all_articles):
        lines.extend([f"{len(all_articles) - len(articles)} already covered in the archive.", ""])
    if not articles:
        lines.append("No new or changed candidates to review." if archive
                     else "No candidates in this snapshot.")
        return lines
    lines.extend(["**Evidence:** RSS or listing collection is not article-body review. "
                  "Article bodies have not been checked and factual claims have not been independently verified.", ""])
    groups = {category: [] for category in DFB_SECTIONS}
    for article in articles:
        groups[dfb_section(article["title"])].append(article)
    for category, entries in groups.items():
        if not entries:
            continue
        lines.extend([f"### {category}", ""])
        for article in entries:
            title = " ".join(article["title"].split())
            date = f"{article['published_at'][:10]} UTC" if article["published_at"] else "Publication date unknown"
            excerpt = " ".join(article["summary"].split())
            lines.append(f"- {markdown_link(title, article['canonical_url'])} · {date}")
            if excerpt:
                # Feed descriptions are short source excerpts, not independently verified summaries.
                words = excerpt.split()
                excerpt = " ".join(words[:24]) + ("…" if len(words) > 24 else "")
                lines.append("  Feed excerpt: " + markdown_text(excerpt))
            else:
                lines.append("  No summary supplied by the collection source.")
        lines.append("")
    return lines


def draft(snapshot, report, verification=None, *, now=None, included_urls=None):
    candidates = briefing_candidates(snapshot, report)
    run_id = snapshot["run_id"]
    findings = {}
    if verification:
        if (verification["run_id"], verification["collected_at"]) != (run_id, snapshot["collected_at"]):
            raise ValueError("Claim verification belongs to a different snapshot.")
        findings = verification["articles"]
    now = now or datetime.now(timezone.utc)
    lines = [
        "# Side Quest Dispatch research briefing draft", "",
        f"Collected at {snapshot['collected_at']} · Collection run {run_id}", "",
        "Review these source links and verified fields before publication. "
        "The original headlines and summaries are in latest.json.", "",
    ]
    if verification:
        lines.extend(["See claim-verification.json for fields still awaiting evidence.", ""])
    previously_seen = set(snapshot["previously_seen_urls"])
    for source in report["sources"]:
        name = source["source"]
        lines.extend([f"## {name}", "",
                      f"Source health **{source['status']}** · {source['new']} new · "
                      f"{source['previously_seen']} previously seen", ""])
        if source["status"] != "ok":
            lines.extend(["**Coverage gap:** source collection was incomplete; absence of candidates "
                          "is not evidence of no announcements or offers.", ""])
        articles = [article for article in candidates[name]
                    if included_urls is None or article["canonical_url"] in included_urls]
        if name == epic.EPIC:
            info = epic.coverage(source, candidates[name], verification, now)
            lines.extend([epic.summary(info), ""])
            articles = [a for a in articles if epic.eligibility(a, verification, now) == "verified"]
            if not articles:
                continue
        if name == DFB:
            lines.extend(dfb_lines(candidates[name], articles, source, previously_seen,
                                   archive=included_urls is not None))
            lines.append("")
            continue
        reported = set()
        for article in articles:
            url = article["canonical_url"]
            finding = findings.get(url, {})
            label = finding.get("subject") or "Open source"
            if label == "Open source" and article["published_at"]:
                label = f"Open source from {article['published_at'][:10]} UTC"
            lines.append("- " + markdown_link(label, url))
            if name == epic.EPIC:
                lines.append("  " + epic.claim_note(finding))
            for line in claim_lines(finding, now):
                key = (label, line)
                if key not in reported:
                    lines.append(f"  {line}")
                    reported.add(key)
        if not articles:
            if source["status"] != "ok":
                lines.append("No candidates in this snapshot; coverage is unconfirmed.")
            else:
                lines.append("No new or changed candidates to review." if included_urls is not None
                             else "No candidates in this snapshot.")
        lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("research-data"))
    parser.add_argument("--output", type=Path, help="Write UTF-8 Markdown to this path")
    parser.add_argument("--verify", action="store_true", help="Check official evidence before drafting")
    args = parser.parse_args()
    snapshot = json.loads((args.data_dir / "latest.json").read_text(encoding="utf-8"))
    report = json.loads((args.data_dir / "source-health.json").read_text(encoding="utf-8"))
    try:
        findings = None
        if args.verify:
            findings = verify(snapshot, report, HttpClient(), datetime.now(timezone.utc))
            write_json(args.data_dir / "claim-verification.json", findings)
        briefing = draft(snapshot, report, findings)
    except ValueError as exc:
        parser.error(str(exc))
    if args.output:
        args.output.write_text(briefing, encoding="utf-8")
    else:
        print(briefing, end="")


if __name__ == "__main__":
    main()
