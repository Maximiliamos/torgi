# Exact auction date recovery, 19 Dec 2026

This change fixes source date observation and retry classification. It does not
deploy, open a provider gate, start a production run, modify reports, or repair
Home rows. TBankrot is excluded from the investigation and read-only inventory;
its parser and access settings are unchanged. The GEO retry patch is separate.

## Safety and evidence

- Require exact source and publication ID, not a title, property match, or a
  URL that only identifies a different lot. On genuine access denial, stop
  rather than trying another automated route. Respect existing manual pauses.
- Do not turn a date without a published clock into midnight. An explicit
  00:00 is valid; offset-bearing clocks are converted to business time.
- Keep the last exact, explicitly observed sale form separate from the latest
  attempt. A later source failure cannot make a historical spurious auction
  date visible, nor can a slow failed attempt replace a newer accepted receipt.
- Known bad stored card bindings are recorded locally without consuming the
  provider-failure budget for the remaining lots; network failures retain
  their existing budget and denial behavior.
- For public offers and other forms without a separate auction, lack of an
  auction time is not a missing value. A parser finding nothing, an access
  failure, or a contradictory form is not proof that the publisher supplied
  nothing.

## Measuring the production outcome

Before changing anything, use `scripts/active-auction-date-inventory.py` via
stdin in the Home map worker. It uses a read-only database transaction
(`REPEATABLE READ, READ ONLY` in PostgreSQL), makes no provider requests,
skips TBankrot, and optionally emits up to three allowlisted public exact-card
URLs per source. It reads all active primary categories, not just real estate
or points that happen to be on the map. Source results distinguish stored
null, display-effective value, proven non-applicability, schema errors,
access failures, unbound identity, and unverified absence.

Use the same script and scope before/after any separately approved production
canary. Compare the same exact lot IDs against dated first-party pages before
claiming a fix; aggregate counts can move when lots enter or leave the active
population. Do not equate catalogue counts, date-work attempts, and map points.
Leave access holds and existing working data in place when a provider cannot
be reached. Repeated broad scans or inferred dates are not an acceptance test.

## Source evidence and remaining gates

| Source | Checked change and boundary |
|---|---|
| BidExpert | Labelled exact detail clocks, ambiguous repetitions and published timezone offsets. Fresh card 1150655 retained two application fields; a separate auction clock was not applicable to its notice form. No blanket timezone assumption for explicitly local or ambiguous text. Unlabelled wall clocks still need independent timezone corroboration; the date worker retains the strict existing GIS-link proof for that purpose. |
| RAD / Lot-online | Date labels are bound to the exact card / approved first-party lot, with phase and duplicate checks. Expected clocks verified with fixtures; the cloud request for product 1487876 had a gateway error, so not a fresh live production result. |
| M-ETS | Exact trade-and-lot procedure fields, mixed markup and conflicting duplicates; date cache contract updated for bounded re-observation. The public exact control 244025-5 returned an explicit 403 from cloud. No automated alternate route was attempted. |
| ARBbitLot | Real exact HTML controls 44914 and 40663 replayed through the date worker. Normal auction has three clocks; public offer has application bounds only, including the labelled last interval. |
| CenterR | Exact structured labels and no fabricated auction or time in the wrong form. Rendered public control 1171636 is separate from known missing rows; raw remote replay was not available. |
| NISTP | Same verified procedure and consistent clocks across the numbered lot pages, with rejection on contradiction. Fresh exact control 502957:4 produced all three Moscow-clock fields. Not proof for the unverified active missing row. |
| SistemaTorg | The live first catalogue page supplied labelled application clocks for 20 procedures that the old catalogue parser omitted. Exact auction controls supplied three clocks; the exact public-offer control supplied two, not an auction. |
| Auction Center | Exact lot grid plus exact general procedure, where the provider publishes the schedule. Live replay of 103570806:1 recovered all three; 11:00 is bid start, not the 12:00 results time. |
| Torgi Russia | No source-adapter or access changes in this patch. Existing exact saved HTML 7241377 is a historical control, not evidence for the missing cohort. The requested missing exact control is 7241279. |
