# Retained period-only timing evidence

Read-only live audit on 2026-12-31 UTC: 573 open auction-date field findings, excluding TBankrot/Fedresurs. The previous successful timing receipt can explicitly establish that a public offer has no separate auction start; a later connection failure overwrites the latest refresh receipt but not the preserved timing receipt and verified application clocks.

For exact NISTP and M-ETS public offers, the field audit now checks both source-bound receipts, a later access error, exact completed form and its explicit non-applicability, absence of conflicting dates, ordered non-null dates and both value-bound proofs with the same content digest and detail URL. The connection failure remains in the operational receipt. No dates are copied or invented. Other sources, ambiguous forms, application-only issues and identity errors remain unchanged.

Same-ID read-only candidate replay: 573 to 564 date findings; seven NISTP and two M-ETS existing period-only publications. Examples: NISTP 509625 lots 93, 94, 95; NISTP 511512 lot 1; M-ETS 254152-12. The exact native auction_at remains NULL intentionally. Not a production deployment or a live source outcome.

After release, verify the exact deployed SHA, run the read-only publication_fields.gaps() audit again and compare these same nine IDs. Validate that their current application dates, exact form, receipt and proof checks are unchanged, their field reason becomes schedule, and operational access errors remain visible. If a later actual conflicting source receipt exists, allow the new evidence to reopen review. No aggregate claim that remaining 564 have been repaired.

Open original cohort: Torgi Russia 288 (260 review, 28 unavailable), BidExpert 104 unavailable, Sistematorg 79 identity, Roseltorg 30 review, AukcionCenter 33, RAD 23, NISTP 7, M-ETS 6, GIS 2, Alfalot 1. GIS PPE records have an explicit direct-sale form but retained auction applicability is unresolved; no substitute date. The residual requires authoritative individual identity and fresh native date evidence; no general source calls or DB writes were undertaken.
