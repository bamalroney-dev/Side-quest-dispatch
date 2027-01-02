# Side Quest Dispatch

A Jekyll newsletter for Disney, Pokémon, gaming, Oklahoma events, concerts, and major news.

Published at https://bamalroney-dev.github.io/Side-quest-dispatch/ after enabling GitHub Pages in Settings → Pages (Deploy from branch: main, /(root)).

New issues belong in `_posts/YYYY-MM-DD-side-quest-dispatch.md`.

For local development, run `bundle install` then `bundle exec jekyll serve`.

See the [research collection guide](research/README.md) for local runs and GitHub Actions artifacts.

## Manage RSS sources

Add or edit feeds in [`config/sources.json`](config/sources.json). This is the
configuration for the public Daily Side Quest Dispatch; do not edit Python to
add a normal RSS feed. Each source has a stable **id**, publisher **name**,
**category**, **type**, HTTPS **url**, **enabled** flag and **targets** list.

For example, to add a publisher's feed to an existing category, insert an
object like this into the `sources` array (replace the example URL with the
publisher's actual RSS/Atom endpoint):

```json
{
  "id": "example-publisher",
  "name": "Example Publisher",
  "category": "Disney Parks",
  "type": "rss",
  "url": "https://example.org/feed/",
  "enabled": true,
  "targets": ["dispatch"]
}
```

- Add a new category name to the `categories` array in display order if needed.
- Use a unique, stable lowercase hyphenated ID. Do not change the existing
  Old School RuneScape ID: research also uses that endpoint.
- Set `enabled: false` to pause a public feed without deleting it. A
  `dispatch` target must be RSS/Atom or an approved website collector and
  belong to a configured category.
- `research_targets` lists editorial discovery URLs, not RSS feeds; these
  remain review-only. Adding RSS to a discovery category does not fetch its
  discovery URLs.
- The current dispatch still applies the same 48-hour age filter and five
  stories per category cap, excluding future-dated and duplicate links.
- RSS/Atom downloads are bounded at 8 MB (8,000,000 bytes); larger feeds
  are reported as unavailable with an explicit size-limit error, never parsed
  as silently truncated XML.

### Official Pokémon news website

The retired Pokémon RSS URL is replaced by the official
[US news page](https://www.pokemon.com/us/news). Its registry entry is
`type: "website"`, `collector: "pokemon-news"`; this is a specific approved
adapter, not a generic scraper for arbitrary URLs.

It retrieves the listing and at most twelve linked US news articles per run,
with bounded requests/response sizes, and stops on access restrictions. It
requires the official article title and `pkm-publish-date` metadata and does not
use modified dates or listing order as evidence of freshness. When the
publisher supplies only a calendar date, the original date is displayed;
the age filter conservatively uses the start of that date in US Eastern time
rather than inventing a publication timestamp. Unknown, conflicting or
unparseable dates are held. The existing 48-hour and history/deduplication
filters and five-story category cap still apply. Partial access is called out
in the public edition and the Actions source coverage report; missing records
are never proof that no Pokémon news exists.

**Phase 1 scope:** the registry also inventories the five existing briefing
sources, but `briefing` routing and enable/disable are not wired to the research
pipeline yet. Changing a briefing-only entry does not enable, disable or add a
research collector. Existing specialized collectors, fallback/verification
rules, five-source validation contract, artifact format and schedules stay
as-is. The OSRS URL is the existing shared endpoint and is looked up by stable
ID independent of dispatch routing. Do not use a generic RSS entry to replace
the Pokémon, Epic, or Luna collectors.

### Verify before merging

Edit on a review branch, run the offline tests, then run the read-only
[Dispatch Recovery Preview](.github/workflows/dispatch-recovery-preview.yml)
workflow for that branch via the Actions tab. The preview never writes an
edition or changes the story index. Review its source report, including errors,
retrieved/selected counts and duplicate/stale exclusions; a green result alone
does not prove every source worked.

```sh
python -m unittest discover -s tests -v
python scripts/build_dispatch.py --dry-run
```

If today's edition is already present, the preview intentionally skips rather
than overwriting it. To check a specific configured RSS feed independently
from the repository root (no publishing, no history writes):

```sh
PYTHONPATH=scripts python -c 'from source_registry import source_by_id; from build_dispatch import read_feed; s=source_by_id("disney-parks-blog"); entries=read_feed(s["name"], s["url"]); print(len(entries), "usable items"); print(*[(x["title"], x["published"]) for x in entries[:3]], sep="\n")'
```

After review and merge, the existing daily schedule picks up the registry.
No additional scheduled job is required.
