# Persisted source-sale exclusion audit

Read-only evidence integrity audit for the previous frozen 2,222
property/identity exclusions. It hashes the exact local snapshot and verifies
source row ID, native publication identity, projection and proof hash.
No class authorizes resetting a flag, restoring a map point, or classifying a
share as whole-property ownership. The historical exact receipts do not
necessarily retain raw provider HTML. A valid digest is not independent truth.

Reproduce on the trusted worker, using a restricted local copy of the
snapshot (never commit it):

    python -m bankrotai.services.source_sale_exclusion_audit /path/to/local/snapshot

The optional --include-ids emits only the bounded 20 native IDs for operator
review, not raw titles, descriptions or coordinates. Scope excludes TBankrot and
Fedresurs. This command starts a read-only transaction.

## Same frozen cohort; current read-only reread

Frozen snapshot SHA256
`fe44cf60ffc6252aa623fa480883299dd113794f490a852b2250362bb5dceffb`.
Reread on 2026-12-31 19:19 UTC, same 2,222 frozen source identities.
2137 have False flags and valid hashes/identity/URL; 85 do not have False flags
and were excluded by other current checks. No DB changes. All receipt dates
are parsed, not accepted from future timestamps.

| Receipt integrity / evidence availability | Publications |
|---|---:|
| BidExpert exact lease | 1730 |
| BidExpert exact share | 25 |
| BidExpert forest use | 4 |
| Roseltorg exact RENT | 76 |
| Legacy share/heritage both receipt title and current text | 186 |
| Legacy share/heritage current text only | 54 |
| Legacy share/heritage receipt title only | 41 |
| Legacy share/heritage neither retained text | 20 |
| Legacy explicit rental title | 1 |
| Total persisted False flags | 2137 |

All 1835 exact receipts validate their respective source-bound digest.
All 302 legacy receipts validate their title/reason digest; their rejected
description was not persisted by the legacy schema. Current text can be older
than the exclusion. 20 neither-text cases (19 Torgi Russia, 1 ETPU) are ranked
first for exact native source review, not automatically reclassified. 5
Torgi Russia cases have retained exact-detail metadata, but the card dates
precede exclusion by 4–20 days, and only catalogue title provenance survives.
A thin newer last_seen timestamp does not prove whole ownership.

Of 38 retained BidExpert exact linked GIS targets, 10 were present locally.
4 matched retained cadastral assets and schedule under the stricter linked
publication corroboration check with an official SALE transaction. All 4
are excluded for share/heritage, which is also present in the official
retained title/description. A SALE code alone is insufficient. The other 6
were not strictly corroborated. No fresh authoritative conflicting sale and
whole-property proof found.

Five anonymized examples (hash of processed ID, not underlying public objects):
BidExpert 00ef52261003 exact lease; Roseltorg 8a2e472a2d65 exact RENT;
Torgi Russia 897f61d9c394 legacy both; Torgi Russia ad23eb897131 receipt
title only; Torgi Russia 140efc61fdaa neither retained text.

## Bounded next step

Use the priority list for a maximum five individually verified first-party
cards in a safe idle window. Confirm current native ID, whole-property
subject (not a share/heritage), explicit sale transaction (not rental),
same asset/cadastral identity, and current source/observation evidence.
Stop on 403/429/verification or other source access failure. Do not retain
raw personal data in Git. If there is no positive evidence, retain review.
After separately approved deploy/backup and only for positive fresh proof,
a bounded correction may use the existing exact source repair flow. This
PR does not clear flags or relax map publication rules.
