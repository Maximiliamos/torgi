# Exact compound publication review

The ordinary GEO worker deliberately does not guess a representative point for
a bundle whose only location inputs are multiple cadastral identities.
An operator can now inspect the exact retained SourceLot array against the
ProcessedLot projection without changing the eligibility, queues or map.

Run python scripts/geo_bundle_review.py <processed-lot-id> [...] on an
authorized database-bearing environment (1–100 distinct IDs). The CLI opens a
read-only PostgreSQL transaction. It checks exact current source publication
identity, active/scheduled state, absence of a single address/cadastre/current
point and rejects excluded TBankrot/Fedresurs aliases. It emits only numeric
projection IDs, hashed cadastral identities and explicit review reasons.
There are no provider calls, coordinate selections, or writes.

Each retained number requires its own evidence. Even a separate object label
in a description is only a role candidate; independent exact geometry and
same-object proof remain mandatory. A share, neighboring reference,
encumbrance, mixed clause, differing source array or region must not become an
automatically selected parcel.

## Frozen same-sample comparison

SHA-256 of both the snapshot and sample was checked against the existing
manifest. On the 16:05:28 UTC snapshot the bundle-only cohort remains 931
publications with 2,743 number links, not independently identified objects.
The six overlapping rows in the frozen sample have no exported role clauses
or structured source array, so they cannot be treated as newly verified.

| Source | Links | Before | After |
|---|---:|---|---|
| BidExpert | 3 | no verified point | 3 source-array-unavailable reviews |
| Alfalot | 2 | no verified point | 2 source-array-unavailable reviews |
| Arbbitlot | 2 | no verified point | 2 source-array-unavailable reviews |
| AUSIB | 2 | no verified point | 2 source-array-unavailable reviews |
| ETP-Profit | 4 | no verified point | 4 source-array-unavailable reviews |
| Roseltorg | 12 | no verified point | 12 source-array-unavailable reviews |

The previous separately authorized exact-ID database audit confirmed that all
25 numbers were retained in raw structured arrays on these six publications.
The new production entry path has not been exercised on that database; tests
use synthetic source/projection pairs and the unchanged frozen sample.
No geometry or queue tasks were created before or after. No production data
was exported to Git. The operator must obtain exact role and geometry evidence
before separately authorizing a repair; this review itself cannot repair pins.
