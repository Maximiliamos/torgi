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
   reads the configured source access gate and the exact source cards; no DB writes. For older blocks use ranges
   for still-linked rows only; the limit is 100 distinct cards per batch.
   Respect source errors/limits. Review the exact evidence, including clocks.
3. From the complete matching checkout (not the running worker), run
   `PYTHONPATH=src python scripts/preview_reported_lot_repair.py --evidence EVIDENCE --first-report 102 --last-report 118 --sqlite-copy COPY`.
   On Windows use `scripts/preview-reported-lot-repair.ps1 -Evidence EVIDENCE -FirstReport 102 -LastReport 118 -SQLiteCopy COPY`.
   An independently approved PostgreSQL read-only role can instead be
   selected with `--postgres-env` and `TORGI_PREVIEW_DATABASE_URL`; there is no
   ambient DB fallback, and the transaction also enforces read-only. Confirm source URLs, field-level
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

## Follow-up: source replay and the map presentation path

A second check used the 19:30 MSK production export as a preimage and local
copies of exact public responses. Twelve distinct cards passed through the
repair preview against isolated SQLite with `PRAGMA query_only=ON`; two
additional reports were repeats of those cards. This is a before/after proposal
on real inputs, not Home DB verification or an applied change.

- #45 and #51: exact auction statuses and prices agree with the stored
  records. #46 and #48: the live markup places cash deposit and auction step
  in the current-price container. Parse them by their labels. Only propose
  clearing a historical price if it still exactly equals the verified step
  for that publication and has no independent current-price proof.
- #48 is timber, not a property sale. #60/#76 are one lease; the exact
  publication is closed and was already rejected by the sale eligibility
  rule. #79 lost a trailing legal note in the replay without losing its
  address. GIS #47/#82 and Roseltorg #101 blocked independent checks (503).
- #62: the exact AukcionCenter lot is paused, despite the words “accepting
  applications” in the status. Results and price-proposal clocks are
  different fields; date-only input does not supply an auction clock.
  #84: the BidExpert notice has no separate auction and its zero placeholder
  is not a verified sale price. #91–94: exact BidExpert responses provide
  application and auction times; #92/#93 are one report target and the other
  items are distinct GIS lot IDs. Provider clock offsets were not inferred.
- #90: exact Rus-On lot #1 remains paused in source. The terminal parent
  procedure and the failed sibling #2 are not evidence that #1 itself closed.
  #52: the public URL returns a catalogue page, not the requested card
  (the parser correctly rejects the identity). #96/#97 were already archived
  in the export. Current map presence cannot be inferred from these facts.
- The map popup previously grouped coincident cards by price and a guessed
  three-hour offset even when ingestion refused to merge them. The frontend
  now uses the backend's exact sale key, rechecks it on opening, and leaves
  different lots selectable at the same point. The detail API also excludes
  unproven legacy duplicate relationships. #73's coincident-points flow is
  tested but not signed off against the live tile.
- #67 and #70 have stored disappearance-based archival despite an active
  source record; #67's stored application deadline was in January. These
  qualify for exact source review, not automatic reopening based on stored
  dates. GIS returned 503 during the existing external verification.

Home baseline: [P16, 16:41:45 UTC](https://github.com/Maximiliamos/torgi/actions/runs/50340658362/job/155292029195)
measured 33,859 published points on deployed main `991c2e5`. Of these, 3,246
lack complete verified applicable timing, including 1,284 of 16,411
Torgi Russia publications. These are not estimates of wrong coordinates,
addresses or cadastral numbers, and are not acceptance evidence for this PR.
The public release endpoint still served `991c2e5`; the current map and its
lot-detail API require sign-in. A live read-only acceptance run and any Home
data repairs are still pending. No changes were made to reports or their export.

## Home read-only acceptance: second pass, 18 December

Home still ran `991c2e5` and served dataset `20261218T181529826723Z-r15`
(35,152 points). A read-only repeatable transaction found all 16 distinct
#102–118 cards in the published layer. Five had no stored clock; nine lacked
at least one of the three fields. These are raw storage counts, not a
demonstrated count of missing applicable dates. Confirmed absence of a
separate auction for notices/minimum-price/public-offer contracts is valid.

| Evidence | Read-only acceptance result |
| --- | --- |
| #103–105, official GIS | Different lots. Start 7 Dec 2026 17:00, deadline 8 Jan 2027 10:00, auction 14 Jan 2027 09:00, all Moscow time. Stored start and auction were absent. |
| #117 / #118, BidExpert / GIS | The detail explicitly links the exact GIS notice and lot. Both independently scoped cadastral sets match. GIS UTC instants translate to Moscow start 14 Dec 2026 17:00, deadline 15 Jan 2027 10:00, auction 21 Jan 2027 09:00. BidExpert text equals the UTC clocks of this pair; do not apply a fixed offset to another sale. Stored official start and auction were absent. |
| #67 and #70, official GIS | #67 canceled despite a future original deadline; #70 succeeded, minimum-price sale with only an application period. Do not reopen by calendar and do not substitute a result or deadline for an auction clock. |
| #107 and #113 | #107 demonstrates a non-address tail, not proven point error; #113 stores a date where the exact source shows property location. Neither case establishes any incidence of wrong coordinates or wrong cadastres across the map. |
| #108 | The exact Torgi Russia card returned HTTP 403 through the ordinary Home worker route. No new source fact trusted and no alternate route tried after refusal. |

### Compare official review to normalized, stored and rendered copies

Run `python scripts/verify_publication_date_trace.py TRACE.json --assert-pass`
on local captures. Format `publication-date-trace/v1`: each case carries
`source_system`, `external_id`, `reviewed` (`sha256` of the reviewed evidence,
and verified ISO timestamps with offset), and observations `normalized`,
`stored`, `map_detail` (each repeats the exact identity and normalized date
field names). Use explicit `null` in `reviewed` only for confirmed
not-applicable fields; omit unverified fields instead. For a naive normalized
or stored value, state `timezone: "Europe/Moscow"` only when that layer by
contract already stores Moscow civil time. The served map detail must always
return an offset. Preserve the authoritative evidence separately; the offline
comparator checks consistency of the captures, not source authenticity.

An exit code of 2 means a date is missing, malformed, changed, attached to
another lot, or violates confirmed non-applicability, and reports its first
diverging stage without returning source IDs or clock values. Exit code 1
means malformed input. Missing stage observations are not a pass. This
command neither connects to a provider or database nor changes map tiles.
For an already published tile, inspect the card's detail payload separately
from immutable tile membership so a date fix need not rebuild the map.

### Changes developed from the read-only acceptance

- Official GIS detail checks the ID at the root of the returned card. Both
  persistence paths keep an exact timing receipt. Contradictory or explicitly
  inapplicable clocks are not served from stale storage. The four-case
  integration test goes through official-shaped input, both SQL writers,
  z12 marker membership, and the actual detail endpoint.
- BidExpert/GIS display linking requires a card-scoped provider cross-reference,
  the exact official notice plus lot, the same complete CAD set, three
  independently corroborated instants and compatible status. The drawer uses
  official GIS dates and offers both links; it does not merge stored rows,
  lists or coordinates, and it performs no provider request. Legacy pairs
  such as #117/118 need a bounded exact refresh to obtain the newly required
  evidence before they can be linked. The timezone treatment is specific to
  the verified pair, not a global BidExpert correction.
- [Stale status review](STALE_STATUS_REVIEW.md) reuses the existing exact-date
  worker's status checks and is separately previewable in a read-only
  transaction. The map detail shows uncertainty without hiding a marker.
  Access refusal or a past stored clock never closes a sale.
- [GEO evidence review](REPORT_GEO_EVIDENCE.md) produces three independent
  verdicts for address, CAD set and point. A point comparison requires a
  precise independent reference to the explicitly selected asset. A legal
  tail in an address does not establish bad coordinates.

Order for subsequent rollout, only after separate write approval: confirm
the exact source facts on an isolated Home snapshot; exercise the read-only
previews above; approve a small explicit batch and its preimage/rollback;
check the drawer dates and status, keeping the current tile version while
possible. Rebuild tiles only when an approved change actually affects
membership or point placement. The read-only checks do not apply any fixes.

### Torgi Russia: explicit HTTP access refusal

A first-party HTTP 401, 403 or 451 stops the page instead of quarantining
individual rows or interpreting the catalogue as empty. The rejected page
cannot publish tentative statuses, archive lots, or update source facts.
Preflight preserves the exact status without retaining response bodies or
query secrets. The durable source hold excludes this source from scheduled
walks, recovery probes, retries, and date refresh; it does not affect other
providers or turn into a network-wide outage through the circuit. A refusal
from a different linked provider does not set the Torgi Russia hold.

Do not change the client identity, network, or the existing operator pause
to get around the refusal. Once the provider confirms permission and request
budget, the operator can record an ISO-8601 UTC approval in
`TORGI_RUSSIA_AUTOMATIC_ACCESS_APPROVED_AT`, with a timestamp strictly after
the stored refusal. The ordinary access checks still apply. The date lane
remains blocked until a verified, authorized probe has succeeded. A later
explicit refusal reinstates the hold. Local snapshot replay does not make
a request and cannot clear the hold or prove provider recovery.
