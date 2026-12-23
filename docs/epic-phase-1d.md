# Epic US promotions

The tracker and research collector use the [official US promotions feed](https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions?locale=en-US&country=US&allowCountries=US).
Each collection uses its own response. Research stores the matching normalized
offers in source health so drafting needs no second request. Product URLs are
reader links. No product HTML, independent review job or local worker is needed.

The shared parser requires a current, dated zero-price USD promotion with a
title and a valid product slug. A standard base game needs a positive original
price. Epic also lists vault giveaways as OTHERS with a zero original price
and a code-redemption flag. Accept these when Epic explicitly categorizes them
as games, freegames and freegames/vaulted. Exclude future teasers, expired
windows, DLC, trials, demos and permanently free base games. Ambiguous records
stay out of editorial selections. A broken catalog cannot confirm zero offers.

The feed establishes promotional pricing and timing. Subscription requirements,
permanent ownership and account eligibility remain unconfirmed. Review checks
the deadline again at edition time and withholds data aged 30 hours or more.
Tracker cache timestamps retain their original age across failures.

The read-only review workflow runs the offline tests, then uses one US catalog
response for the tracker and editorial rehearsal. Inspect catalog_requests,
coverage, offers and editorial_urls in the review artifact. An outage is distinct
from a valid empty response. No review run publishes or archives content.
