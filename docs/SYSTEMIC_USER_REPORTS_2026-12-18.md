# Systemic fixes from «Сообщить об ошибке», 18 December 2026

Baseline: main `991c2e5`. No report text, export workflow, report disposition,
production database, DNS or published tiles were changed by this branch.

## Coverage and dispositions

The 19:30 MSK export had 118 reports for 110 card IDs; numbers describe
the export, not the number of defective lots.

- **1–44**: historical dispositions are recorded in
  [the prior verified review](REPORT_CASE_VERIFICATION_2026-11-18.md). The
  export lacks a current publication identity for 41 of those report rows.
  Do not reconstruct, reimport or otherwise alter them as part of this repair.
- **45–101**: 57 reports for 53 card IDs. The repeated themes below were used
  to cross-check the fixes. Separate primary source verification remains open.
- **102–118**: 17 reports for 16 cards; 108/109 are repeated feedback on one
  card. Table entries describe code or source evidence, not a live repair.

| Reports | Code/verification | Follow-up still needed |
| --- | --- | --- |
| 102, 117 | Exact BidExpert HTML replay: one and five gallery links respectively (previously no extracted gallery). Read scoped media, retain it through list refresh and allow the exact image hosts in map CSP. Date labels now use the correct stage/slot. | Verify images in deployed UI and the provider's display clock. The format on 102 is a notice, not an auction requiring a separate auction date; the exact title says “Аренда земельного участка”, so it must stay out of the sales map rather than gain a sales marker. |
| 103–105 | Different cadastral plots, not a duplicate trio. GIS timing now requires an exact lot or bound notice and ignores result/neighbor dates. | Authoritative GIS replay; cloud endpoint returned 503. Do not assert a user-supplied clock. |
| 106 | RAD now checks the combined detail/list timeline; incompatible fields cannot supply trusted evidence. | Verify whether there is a genuine copy or a later procedure; verify the exact RAD clock. |
| 107 | Torgi Russia address parser cuts non-property tails; multiple asset CADs remain an array. Synthetic regression. | Verify the exact card (403 from cloud) and keep GEO untrusted until the new input is compared with an independently verified location. |
| 108–109, 111 | Exact identity/value checks for Torgi Russia catalogue clock; a detail conflict cannot silently be replaced by a catalogue value. | Exact Torgi Russia response (403 from cloud); no live dates inferred. |
| 110, 112, 114–116 | Exact terminal evidence stays authoritative against a shallow catalogue refresh. Active public offers no longer close just because stored windows ran out. | Verify each publication. CDTRF #373610 confirms the October procedure corresponding to 114 did not take place, but a later sale of the same asset is separate. Do not propagate closure by CAD. |
| 113 | Exact ARBbitLot HTML: designated asset cell gives the address; adjacent schedule label no longer leaks. Explicit lot-level terminal status overrides unrelated pause text. Existing application period still parses; no separate auction. | Read-only preimage/diff of current card; no action in DB or UI taken. |
| 117–118 | BidExpert exact card explicitly links the GIS lot number. Audit can find this and all similarly linked pairs; no auto-merge, given different displayed clocks, and GIS direct 503. | Compare the same procedure, lot, asset set and timezone at both sources before deciding how to group displays. |

Across 45–101, the same timing/status mechanisms cover classes of issues, not
a claim of live resolution. #48 is already rejected by current commodity
eligibility on projection replay. #73 has an existing coincident-points
picker and offline tests; verify it with the actual map dataset. #46–47
(prices/source link), #52, 96–97 (broken detail), #53, 56–58, 71 (geo),
#101 (lease), #62 (Aukcioncenter timing) and #79/82 (other address
sources) still require exact source/UI verification. #60/76 refer to one
BidExpert lease: the exact detail confirms the lease right and the existing
sale filter rejects it. The provider's wider “Вид торгов” category is retained
as context only, not used to infer rental for mixed lease/sale categories.
Confirm the existing map copy is no longer served after an authorized refresh.
Keep prices, link
availability, coordinate evidence, transaction type and timing independent.

## Preventing repetition

- Sale equality requires **the exact lot-specific URL and the same complete
  cadastral set**. A common parcel, address or price is not sufficient.
  Different fragments can select different lots. Cross-provider explicit
  links can go to review, not a merge based on cached clock similarity.
- The read-only integrity audit can scan all exact-linked live projections
  for similar signals. It keeps exact source provenance, timing
  applicability, missing stored photos and possible duplicates separate.
  Existing catalogue completion and coverage guards are not bypassed.
- Evidence collection is bounded to an explicit report window and exact
  identities. Retry only reuses fresh evidence with a matching digest and
  identity; field absence does not erase a historical value by default.

## Staged acceptance before production edits

1. On authorized Home access, use the branch's code in an isolated read-only
   environment, not in the running worker. With an independently verified
   read-only DB role, run
   `python scripts/data_integrity_audit_readonly.py --include-report-signals --include-quality`.
   Retain counts by source and exact sampling IDs. Candidate counts are not
   counts of factually wrong addresses, CADs, status, or source photos.
2. In the Home network, replay verified public detail pages. The collector
   `python scripts/reports-source-evidence.py --snapshot SNAPSHOT --output EVIDENCE --first-report 102 --last-report 118`
   performs source reads only, no DB changes. For older blocks use ranges
   for still-linked rows only; the limit is 100 distinct cards per batch.
   Respect source errors/limits. Review the exact evidence, including clocks.
3. Run `scripts/preview-reported-lot-repair.ps1 -Evidence EVIDENCE -LastReport 118`
   only with the matching code and the approved read-only configuration; the
   transaction also enforces read-only. Confirm source URLs, field-level
   differences, media counts, protected reviews, and unchanged unobserved
   fields. A preview is not a write authorization.
4. For analogous non-reported lots, generate proposed exact checks from
   the audits, not source-specific hardcoded report IDs. Do not run the
   physical-removal workflow for this repair. Review empty/partial/blocked
   source reads separately. Compare GEO using the existing shadow comparator
   only on exact inputs. No broad geocoding or tile rebuild from review signals.
5. For a separate approved write stage, use verified backup/restore and a
   small explicit cohort of rejected/accepted safe changes, preserve actual
   previous row/link/GEO state and the current map version, rehearse rollback
   in isolation, then rerun evidence and compare by exact publication.
   Nothing should go to the live map until the acceptance checks pass.
