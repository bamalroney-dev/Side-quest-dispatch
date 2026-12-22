# Epic US evidence study, December 18, 2026

Captured reduced fields from https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions?locale=en-US&country=US&allowCountries=US and https://store.epicgames.com/p/plateup-a99631?lang=en-US outside Actions. The HTML fixture omits descriptive copy and unrelated fields. Replay at 20:31:10 UTC for comparison with production run 50382317733. This is a replay time, not the fetch time.

Both catalog entries are OTHERS, vaulted, code-only flagged, and priced 0/0 USD. The upcoming placeholder shares the active item's namespace and item ID. Use the offer ID and window to distinguish them. The API alone cannot prove former price or entitlement here. Main ignores both. The December 15 fixture also has a vault offer, but its reduced product example uses a flat Offer and explicit base-game wording.

The December 18 product request returned 200 locally. PR 31 still withheld PlateUp! with the full response. Its verifier reads a flat Offer, while the price is under AggregateOffer.offers[0]. Disabling the edition check alone still failed. It also treats every non-BASE_GAME as an edition requiring explicit base-game wording absent from this page. The visible former price is $19.99 and deadline 16:00 UTC December 19. This does not establish subscription eligibility. Runner 403s remain a separate limitation.

Next: handle a single matching nested offer, reject ambiguity and mismatched identity, require independent full-game evidence and keep unresolved candidates pending. Never promote solely on zero price. Check the previous verified timestamp and expiry separately. Validate on the runner and across another rotation before rollout.

Offline: python -m unittest discover -s research/tests -p test_epic_phase1d.py -v

## Phase 1D.5 editorial handoff

Research uses the current US catalog and a second official check. The public
tracker's saved offers cannot supply editorial evidence. An empty catalog needs
an explicit total of zero. A failed recheck makes delivery partial while leaving
unrelated research available. Check the manifest warnings, source-health.json
and claim-verification.json for the affected stage. The editorial status report
includes epic_coverage counts and an HTTP 403 flag.

A listing needs matching title, product URL, promotion window, US zero price and
deadline. The archive receipt omits unresolved offers. Draft generation checks
again at the later of review time and midnight Central on the edition date.
Refresh the selection if verification is 30 hours old or the offer has ended.
The 30-hour limit matches the tracker. Product-only evidence leaves subscription
terms unconfirmed. Deadlines display in America/Chicago alongside the UTC evidence.

Replay with python -m unittest discover -s research/tests -v. The December 18
fixture exercises both product success and access denial. Live runner access
and a subsequent rotation still need validation before rollout.

## Phase 1D.7 independent product check

The read-only Phase 1D runner records a fallback request only for an HTTP 403
on an exact product with a unique active US catalog identity. A catalog refusal,
rate limit, price conflict or invalid page cannot trigger this path. The runner
does not retry a refused host. Its result stays inconclusive.

Download the epic-runner-review artifact from the expected branch and commit.
Extract epic-runner-review.json. From a trusted independent checkout with
normal public access to Epic, run the following within one hour of the report
and before the promotion ends.

    python -m pip install -r research/requirements.txt
    python -m research.epic_fallback epic-runner-review.json

The command uses two fresh official catalog and product reads. It checks the
offer ID, namespace, type, title, product, market, window and existing full-game
evidence rules. It never follows a URL supplied by the report. A verified result
prints JSON containing the source evidence and a single-offer Markdown preview.
This is a manual review aid. It does not mark the runner successful, write a
tracker snapshot, create an archive receipt, publish, or update Notion. A
pending result exits 1 without a draft. Leave it pending if Epic denies access.
Request another run after expiry or rotation. Never reuse a previous preview.

## Phase 1D.8 automatic handoff

Relevant pushes on review/phase-1d-epic-verification now start the review.
A single eligible 403 triggers a separate GitHub-hosted job. It downloads
the producing job's artifact by ID, checks run, attempt and commit, then runs
the Phase 1D.7 check once. The two jobs may encounter the same access limits.
If rerunning, rerun all jobs so that the report belongs to the current attempt.

Read the independent job summary and epic-independent-review-<attempt>
artifact (one day retention). Only verified_for_review contains a preview.
Pending means no usable evidence. The original rotation result stays unchanged.
An expired offer must never be used even if its old artifact is still available.
The offline tests and workflow can succeed with a pending result. No schedule,
production credentials, website write or archive action is involved.

### External review worker

If both hosted jobs lack product access, a trusted independent machine with
ordinary Epic access can consume pending work. Use a reviewed checkout and
GitHub CLI authenticated with Actions read access for this repository. Install
the research requirements, then start once on that computer.

    python -m research.epic_watch --output-dir "$HOME/.sqd/epic-reviews"

The foreground worker checks every two minutes while running. Use --once for
a single poll. Stop with Ctrl+C. No scheduler or service gets installed.
It reads the latest matching run from the last 30 branch runs and accepts only
completed successful runs with both matching artifacts and a pending hosted
result. It never checks out or executes downloaded code. Each run and attempt
gets one local JSON file, reserved before network verification. Keep this
directory between restarts. An interrupted empty file means no usable evidence.
The output is private review material only. Check the deadline before use.
