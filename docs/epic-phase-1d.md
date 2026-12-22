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
