# All active primary records without dates, Home, 19 Dec 2026

At 11:31 MSK a read-only Home snapshot contained **11,361 active primary
records with no display-effective auction dates** among 26 registered
marketplaces, excluding TBankrot. Eight marketplaces had zero-date records.
This is the live baseline while the separate manual full catalogue run was
still working. It is not a production result of this patch.

| Source | Zero effective | Findings |
|---|---:|---|
| BidExpert | 7,310 | 7,308 had no exact date-refresh receipt and no successful/verified detail marker; 2 had an access error receipt. This is principally a coverage gap, not evidence that the publisher supplied no dates. |
| Torgi Russia | 2,757 | 2,235 held without a receipt; 487 parsed empty; 19 schema mismatches, 12 unclassified errors, 1 access error, 3 with hidden legacy values. 442 carried a verified exact GIS target; most cannot supply current evidence. |
| RAD / Lot-online | 616 | 587 exact refreshes accepted the response but returned no dates; 29 lacked that receipt. Existing detail status was success for 612 and failed for 4. |
| M-ETS | 483 | All had accepted-empty receipts, 474 retained a parser cache-contract marker. Fresh exact evidence is still required. No same-native duplicate group in the active primary snapshot. |
| SistemaTorg | 127 | All were legacy procedure identities without a verified individual lot pair. |
| Auction Center | 33 | All were legacy procedure identities. Despite the historical general marker, none retained the exact numbered-section proof. |
| ARBbitLot | 27 | 25 lacked a date receipt and 2 parsed empty. All have a successful ordinary detail marker. |
| CenterR | 8 | All 8 parsed empty. At least one exact public page rendered a published application period and a terminal status despite the active date-less projection. |

Current NISTP has no zero-date rows in this population. Blank exact responses
do not establish that the source never published a date. Older inactive,
archived, duplicate and unscoped results are not merged or archived by
this work. Relevant dates from the same procedure are not enough to establish
which individual property was stored in an old row.

## System changes and boundaries

- Bounded date waves prioritize entirely missing schedules without starving
  partial-schedule or lifecycle work. In stubbed testing, a 1,200-row
  zero-date cohort behind 1,600 older partial rows was covered in five
  500-item waves while both other lanes continued advancing. This is not a
  forecast for Home speed.
- If a provider's dates were previously deferred and its gate later allows
  access, the scheduled watchdog can restore the source using its durable
  last checkpoint even after unrelated sources continue. Existing busy
  lease, access refusal, manual pause and provider cooldown checks remain.
- An independently identified individual 404/410 or a known exact
  BidExpert catalogue retraction records publication unavailable, not a
  network failure and not closure. Unknown redirects and provider-wide
  refusals retain their previous guard. Exact partial RAD clocks are kept
  when a linked first-party card disappears; actual offers are not augmented
  with speculative periods or status.
- M-ETS exact owner-saved HTML can now be checked without a network request
  or database access. A legacy procedure report measures whether the
  numbered identity can be proven, rather than picking a sibling lot.

Real database work requires a separately approved limited rollout and exact
first-party checks for the accepted-empty clusters. Do not retry denied
providers merely to chase a zero count. Progress after rollout should compare
the same initial IDs, independently applicable date fields, and source access
outcomes; separate actual newly recovered dates from property counts, new
catalogue rows, and verified terminal statuses.
