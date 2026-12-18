# Research collection

The pipeline collects evidence for Side Quest Dispatch review.

| Source | Collection and coverage |
| --- | --- |
| Disney Food Blog | [FeedBurner](https://feeds.feedburner.com/disneyfoodblog/feed), then the [original RSS feed](https://www.disneyfoodblog.com/feed/), then [The Latest](https://www.disneyfoodblog.com/the-latest/). A fetch error, invalid RSS, or zero usable records advances to the next endpoint. |
| Pokémon TCG | Reuses the existing official news and press discovery parser. Candidates retain `needs_verification`. Verify release dates, products, and prices against official evidence. |
| Epic Games Store | Checks Epic's U.S. storefront data for active zero-price base-game promotions with a dated offer window. Verify claim terms on the [store](https://store.epicgames.com/en-US/free-games) before briefing readers. Repeated promotions for a product share its URL in history. |
| Amazon Luna (Prime Gaming) | The [Amazon Game Studios newsroom](https://www.amazongamestudios.com/en-us/news/) provides monthly Luna announcements. The snapshot links to the newest announcement. Individual PC claims, member eligibility, and deadlines need verification on the [claims page](https://gaming.amazon.com/). |
| Old School RuneScape | Reuses the official OSRS RSS endpoint in the editorial source registry. |

## Run locally

From the repository root with Python 3.10 or newer, preferably in a virtual environment:

```sh
python -m pip install -r research/requirements.txt
python -m research
```

Reusing the same `--output-dir` continues the collection history. The default is `research-data/`. Use `--verbose` to see why individual RSS entries were skipped.

| File | Contents |
| --- | --- |
| `latest.json` | Unique articles from the most recent usable collection, plus the URLs already seen on earlier runs. An initial failure creates an empty snapshot with a null run ID. |
| `source-health.json` | The latest attempt's source status, fallback checks, HTTP errors, retries, and new, repeated, duplicate, and skipped article counts. It includes the current snapshot's run ID and the last successful collection time. |
| `history.sqlite3` | All runs and the latest observed metadata for each canonical URL, with first and last run IDs. Back up this file to preserve history. |
| `briefing-draft.md` | The workflow generates a review draft with up to three linked candidates per source, with new URLs first. |
| `claim-verification.json` | Source URLs and field-level results for the selected gaming candidates. Results can be verified, unverified, conflicting, or unavailable. |

Articles are validated against [the article schema](article.schema.json). Canonicalization prefers FeedBurner's original article link, collapses the publisher's www and bare domains, strips tracking parameters and fragments, and keeps other query parameters. Publication timestamps are converted to UTC when available. Website discovery uses dated publisher links and their visible titles, coalesces repeated links, and returns up to 30 articles with a null publication timestamp and empty summary. RSS entries may also lack a publication timestamp. Metadata is source-reported and can include older articles. Use `latest_published_at` to judge feed freshness.

The database is authoritative. Each JSON file is replaced atomically, and the run IDs show which attempt a reader is seeing. A partial failure preserves the successful sources in the new snapshot and reports failures with their last successful collection times. A failed run without usable results exits with code 1 and keeps the last usable snapshot. A successful fallback or malformed records report `degraded`. Within a run, if two sources return the same canonical URL, the first collector's record goes into the snapshot and the later source reports the duplicate.

To generate the review draft locally from the current snapshot:

```sh
python -m research.briefing --verify --output research-data/briefing-draft.md
```

The draft identifies failed sources and refuses to use a prior snapshot after a failed collection. It links to candidate sources and includes only structured claims that passed verification. The original headlines and summaries remain in `latest.json`. Omitting `--verify` generates a link-only draft without fetching evidence.

Pokémon release dates require a unique product match and an exact date in the official press schedule. Pokémon MSRP still requires separate official product evidence. Epic's price and deadline require a fresh U.S. catalog response that matches the collected product and promotion window. The briefing omits expired offers. Amazon Luna's announcement can help identify games for review. Account-specific claims, eligibility, and deadlines require a separate check.

## Run on GitHub Actions

GitHub schedules **Research collection** daily at **6:00 p.m. Central** using `America/Chicago`. The scheduled run restores history from the latest successful **Research collection** run on `main`. If its artifact is unavailable, run collection manually with an available prior run ID, or leave that input blank to deliberately start new history. A successful scheduled collection starts the separate editorial archive job. Its result appears under **Research editorial handoff** in Actions.

To collect manually, open **Actions → Research collection → Run workflow** and select the desired ref. Download the `research-data` artifact from the run summary. Failed collection runs also upload their diagnostics when available. The workflow uploads artifacts with read-only repository permissions.

GitHub runners start with an empty filesystem. For a manual run, supply the numeric `history_run_id` from a prior run in this repository whose `research-data` artifact is still available. Save `history.sqlite3` separately when you need to retain history beyond GitHub's artifact retention period.

## Editorial handoff

**Research editorial handoff** archives successful scheduled collections and supports manual archive and publication review. Both operations read a completed **Research collection** run on `main`. For manual dispatch, use the large run ID from the Actions URL.

1. Configure the `NOTION_TOKEN` repository secret with a Notion connection that has read and insert access to the briefing archive. Connect it to the archive page in Notion and set its UUID as the `NOTION_BRIEFING_PARENT_ID` repository variable.
2. Run **Research editorial handoff** on `main` with **archive**. The workflow creates a review page titled **Side Quest Dispatch Research Review** followed by the run ID. A repeat checks the page and its receipt before reusing it. Use one handoff path at a time for each run.
3. An editor reviews the sources in that page and copies the exact source URLs they select. Run the workflow with **draft_pr**, the same run ID, the selected URLs separated by spaces, and the proposed edition date. The workflow proposes a separate research roundup in a draft PR from a review branch. It checks the archived receipt before accepting any URL. If the repository policy blocks Actions from creating a PR, the run reports the review-branch comparison link for opening it manually.
4. Use the **editorial-status** artifact to refresh the **Side Quest Dispatch Research Status** Page in the Personal Command Center. The report includes source and handoff status and flags dated source material or last successful collections older than 48 hours. Updating the Space Page uses the connected Pages tool.

The Notion archive receipt records which source URLs appeared in the review draft and their verified fields at the time. Collection history still tracks which URLs were fetched. Repeat coverage stays out of later Notion drafts unless a verified field changes. If a run has no new or changed items, the workflow reports that outcome without creating a review page.

For a local preview, download and extract the collection artifact:

```sh
python -m research.editorial_cli preview --run-id 46142444937 --data-dir research-data --output-dir research-data/editorial-preview
```

The preview produces Notion-ready Markdown, a receipt, and a status report. Pass `--receipts` with a JSON array of prior archive receipts to preview coverage filtering. To preview a particular publication selection, use `review` with `--edition-date`, one or more `--select-url` options, and `--receipt` with the archive receipt. This writes `edition-preview.md` locally. The publication workflow reads the actual receipt from Notion before opening a draft PR.

## Troubleshoot

- Read `source-health.json` for the endpoint, error stage, attempt count, and HTTP status when available. The HTTP client uses a 12-second socket timeout and up to three attempts for transient errors. Backoff is capped at 30 seconds.
- For a 403 or an HTML challenge page, confirm the publisher's endpoint availability and try another run later. Website discovery depends on the publisher's markup and access rules.
- If the workflow cannot restore history, verify the prior run ID and artifact availability. For local storage or export errors, verify write access and free space, then rerun against the same database.

## Offline tests

```sh
python -m unittest discover -s research/tests -v
python -m unittest discover -s tests -v
```

The repository suite uses Bash and Git. Run it on Linux or WSL to match the GitHub runner. The research tests use local fixtures and mocked HTTP responses.

## Reliability contract (review branch)

Milestone 1 adds explicit JSON schemas and offline checks; it does not change the scheduled collection or editorial handoff. For a completed collection package, run `python -m research.validate --data-dir research-data` to write `validation-report.json` and return nonzero for invalid packages. Use `--expected-date YYYY-MM-DD` only when validating a specific intended Central date, for example a historical fixture or a run that crossed midnight. The manifest command `python -m research.manifest --data-dir research-data` expects the four `STAGE_HISTORY`, `STAGE_COLLECTION`, `STAGE_VERIFICATION`, and `STAGE_VALIDATION` environment outcomes from the orchestration layer. It recomputes validation against the package, writes `run-manifest.json` and `run-summary.md`, and exits nonzero if handoff is not ready. Pass the same explicit intended date to both commands when needed. Missing or invalid outputs block handoff; degraded or failed individual sources can produce a partial package if current usable data remains. These commands do not write to Notion or publish anything. The branch-only review workflow runs both offline test suites.

## Bounded execution and history recovery (Milestone 2)

The collection CLI now runs each configured collector in a separate child process. The default wall-clock limit is 120 seconds per source and 660 seconds for collection, configurable with `--source-seconds` and `--total-seconds`. Timeout, process exit, invalid output and unexpected exceptions are recorded separately; remaining sources continue while time remains. Sources not attempted because the total budget expired are marked accordingly. On timeout, the interrupted source's unfinished batch is discarded (its worker logs remain in Actions); completed sources and previously committed history are preserved. Existing endpoint retry policies are unchanged. The collection writes `execution-report.json` and extends per-source health with durations, attempted flags and execution errors. A runner cancellation or process kill may still prevent finalization.

To safely restore history into a new directory, run `python -m research.history --data-dir review-research-data` with an authenticated GitHub CLI. The command considers at most five successful main-branch Research collection runs, with a 120-second recovery budget and 30-second maximum per GitHub call. It verifies provenance, SQLite integrity and required metadata before atomically installing a database; it will not overwrite a local database. If the newest artifact is missing or corrupt, recovery from an older artifact is flagged as a possible history gap. An explicit `--run-id` is exact and will not fall back. If none can be restored, the command exits nonzero rather than resetting history. `--new-history` is the explicit opt-in for a new baseline. The `history-report.json` report records attempts, selection, duration and gaps; manifests with recovered or new history are partial even if all collectors succeed. Do not promote a review artifact as authoritative history.

The branch-only **Reliability contract review tests** workflow runs both offline suites on push. Its optional manual `run_collection` job uses the bounded history and collection commands, verification and validation time limits, the intended Central date, and always-attempted manifest/artifact finalization. Its artifact is named `research-data-review`, not `research-data`, so production history selection and Notion handoff cannot consume it. It is read-only, uses no Notion secrets and never publishes. The 20-minute job budget leaves a finalization margin under normal bounded stages; GitHub cancellation, infrastructure stalls, or an overall job timeout can still prevent upload. The scheduled production collection and editorial workflow are unchanged until Milestone 3 review and approval.

## Phase 1 integration (proposed; review branch only)

The proposed production collection workflow keeps its schedule, artifact name and permissions. It restores validated history, runs bounded collection and verification, validates outputs, and requires manifest finalization before a successful conclusion. Failed runs attempt diagnostic upload. New baseline creation is explicit; manual non-main tests use the review workflow. The editorial CLI checks successful main-run provenance and reads the immutable producer workflow to distinguish pre-contract artifacts from new artifacts. New artifacts require a matching manifest, validation report, producer identity, diagnostics and file hashes before archive or draft-PR actions. Historical legacy artifacts without a manifest retain existing editorial checks. New partial runs remain eligible with explicit warnings. Offline preview uses --require-manifest and no Notion credentials or writes. The review workflow runs isolated live collection on review-branch pushes; it never creates a production artifact or triggers production editorial handoff.

Rollback: if approved and deployed later, pause any affected handoff, revert the Phase 1 workflow/code changes through a normal reviewed revert, preserve all production artifacts and SQLite history, and restore the most recent known valid main history artifact for the next collection. Never reset history or delete archive receipts. Confirm prior collection and editorial behavior with offline tests and a read-only preview before resuming. No rollback or deployment is being performed by this review.

### Final review: history continuity

History recovery considers the latest five completed main-branch collection runs, including failed runs with valid committed SQLite history and matching exported snapshot/health. Failed verification does not erase a committed collection. Missing or mismatched exports are rejected; fallback, inherited gaps and exact manual history selections carry a possible-gap warning. The editorial status Markdown displays reliability warnings. No production data is written by review CI.

## Phase 1B: reliable delivery (proposed)

Primary collection moves to 3:17 PM America/Chicago; a separate recovery workflow runs at 5:37 PM. Recovery scans at most 20 recent successful main collection runs and downloads at most five same-day candidates. It checks producer provenance, manifest/date, schema, diagnostics and hashes, accepting complete or usable partial packages with warnings. Missing/expired artifacts and invalid downloaded packages are not valid; API/transport uncertainty fails closed rather than claiming absence. Only when no valid candidate exists does it dispatch the same Research collection workflow with delivery_recovery=true. The separate workflow prevents successful no-op runs from confusing existing consumers. Its actions:write permission is scoped to dispatch, with no Notion or publishing secrets. A primary already underway or delayed until after recovery can still cause an extra serialized collection; unchanged history restoration and receipt deduplication protect continuity. This is a conditional check at decision time, not an exactly-once scheduler. GitHub scheduling delays remain possible.

Every successful new collection uploads the unchanged research-data artifact, then a small separate briefing-input-index artifact. The index binds actual artifact ID, producer run/commit/ref, Central date, snapshot ID, source coverage, warnings and nine hashes (seven package files plus manifest and validation report). Consumers first locate the newest eligible successful Research collection on main, download the small index where present, verify identity/date and then fetch and parse the named research-data package. The index is a pointer, not evidence that ingestion or claim verification has happened. Phase 1 legacy packages without an index remain compatible. A failure to create the index fails the collection, but committed history remains recoverable. A manual collection does not auto-archive unless explicitly dispatched with delivery_recovery=true; the editorial workflow checks the producer index, then applies the existing package gate before Notion initialization. Existing scheduled archives and manual archive/draft PR paths remain unchanged. Review CI generates only review-named artifacts and runs a read-only production probe, never dispatches recovery or accesses Notion.

Deployment acceptance: verify a primary run and index; confirm recovery skips when the package is valid; exercise recovery with a missing/invalid package under explicit approval; inspect history continuity, archive receipt deduplication, and actual evening briefing ingestion/read-back. Rollback by reviewed revert of Phase 1B only, retaining Phase 1 and all research-data artifacts, history and archive receipts. The ChatGPT scheduled task remains unchanged; after approval it can optionally use the new index for discovery, but still must parse the full package.

### Phase 1C — incident-specific source reliability (Dec 10–15, 2026)

The production checkpoint for Dec 15 was GitHub Actions run **49576084430**
(artifact **16898121410**, SQLite snapshot 23, 365 historical URLs). The
Dec 10–15 Pokémon failures were not a lack of announcements: the old general
news path redirected to `/us/news` and the old press home redirected to
`/en/User/ExternalRedirect`. Both served no usable candidates. The new official
TCG hub and migrated newsroom are independent entry points; the North American
publisher schedule is a bounded fallback when either fails.

* Pokémon: use `https://www.pokemon.com/us/pokemon-tcg` and
  `https://pokemon.gamespress.com/`. Filter the migrated newsroom's headline
  links, not assets, locale links, or product navigation. If an endpoint fails,
  use `https://press.pokemon.com/en/Items/Schedule/Trading-Card-Game` for linked,
  dated products from 60 days before through 365 days after collection. Schedule
  discovery is **not** a substitute for complete announcement coverage: keep the
  source degraded if a primary fails. A 200 access challenge or redirect
  interstitial is not a healthy empty result. No attempt is made to bypass an
  access challenge. No inferred MSRP or release date is published.
* Epic: the official US promotions feed on Dec 15 contained a future mystery
  teaser and Skull and Bones Deluxe Edition (type `OTHERS`, code-redemption
  placeholder, original/discount prices both 0). A strict BASE_GAME filter lost
  the active offer. The official [product page](https://store.epicgames.com/p/skull-and-bones--deluxe-edition?lang=en-US)
  identifies a full-game edition, USD 0 with a former USD 39.99 price, and a sale
  end of Dec 17 at 16:00 UTC (10:00 AM Central). The shared parser verifies
  an active promotion's exact slug, title, product URL, USD price, full-game
  evidence, and deadline on the public product page before accepting a vault
  or edition. The 1ms inclusive PDP deadline discrepancy uses the earlier
  promotion deadline. Upcoming teasers, add-ons, expired offers, and permanent
  free base games are not claimable giveaways. Unverified active shapes are
  coverage issues, not a successful zero; the tracker refuses to overwrite its
  previous snapshot on incomplete results. The standard paid BASE_GAME path
  remains supported. The collector and claim verification both use the shared
  parser, and review claims cite the product page when necessary.
* Recovery: after every source has its initial isolated attempt, only degraded
  or failed Pokémon and Epic workers receive one bounded retry (45s and 60s
  maximum, constrained by remaining per-source and total budgets). The better
  complete batch wins; do not combine conflicting offer windows or rerun healthy
  sources. Initial/retry endpoint outcomes and selection are kept in source
  health. Existing daily delivery recovery still refuses redundant full
  collection for a valid partial artifact; its probe now explicitly reports
  unresolved source gaps. No schedules or archive policies are changed.
* History/Notion: exact legacy press release slugs have a migrated identity.
  Existing canonical history rows and receipts remain untouched, and the new
  reachable URL inherits the first-seen ID. Receipt comparison treats exact
  aliases as the same item, while still allowing newly verified claim changes.
  There is no fuzzy title matching, history reset or Notion write in review.
  Legacy run manifests retain their existing checksum/diagnostic contract.
* Review: `.github/workflows/phase-1c-review.yml` runs on the dedicated review
  branch with read-only contents/actions access and isolated artifact names.
  It restores production history read-only, collects, verifies, validates,
  builds a manifest and runs the offline editorial preview. No production
  publishing, archive, or write permission is enabled.

Fixtures in `research/tests/fixtures/phase1c` are compact reproductions of
the observed endpoint and payload shapes, not complete scraped pages. Run
`python -m unittest discover -s tests -v` and
`python -m unittest discover -s research/tests -v` before considering approval.

### Epic endpoint diagnostic (review branch only)

The diagnostic is a separate, read-only experiment to investigate HTTP 403
from GitHub-hosted runners. It never changes the collector, tracker, history,
briefing index, archive, or public site. The review workflow runs on pushes
to `review/phase-1c-source-reliability` that change diagnostic files or its
shared parser/HTTP helpers, with a 120-second execution limit and contents:read.
It uploads `epic-endpoint-diagnostic-review/report.json` as a distinct
14-day review artifact. There is no production schedule.

From the repository root, an independent local run is:

```sh
python -m research.epic_diagnostics --output /tmp/epic-diagnostic-review/report.json
```

It makes ordinary HTTPS GETs to the existing US promotions feed, the official
free-games page and up to four exact current offer pages; product identities
come from the live feed, not a fixed test title. It records HTTP status,
public final host/path, redirect status, content type, byte count and timing,
then checks the existing exact product verifier. A reachable landing page,
matching link or embedded mention is only discovery, not full offer evidence.
Refused product requests are not retried or worked around; rate-limited store
requests stop further product checks. No credentials, cookies, full HTML,
private query values or exception internals are included in the artifact.
The workflow succeeding means the report was generated, not that the offer
was verified. Inspect `outcome`, `unresolved_offers` and the individual
endpoint results.

Do not adopt another evidence provider until it proves the exact offer/edition,
US zero price and active deadline, with evidence that it includes a paid full
game. Epic's documented in-game e-commerce SDK is not assumed to provide a
public all-store catalog. A failed diagnostic remains review evidence; it
cannot mark an offer verified or clear the tracker.
