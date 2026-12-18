# Home acceptance: reports 102–118, 18 December 2026

**Decision:** the exact GIS date-only pilot is eligible for separate rollout
review. Real-data staging is partial; not a production sign-off. No main merge,
deployment, report edits, worker tasks, DB writes, GEO refresh, or tile rebuild.

## Home baseline and acceptance

Home snapshot at 20:05:56 UTC: dataset `20261218T200417814759Z-r15`,
36,558 points, 53,328 tiles, deployed main `991c2e5`. All 17 reports resolved
to 16 exact distinct cards; all 16 were found in their actual bounded z12
tile neighborhoods (15 active, #113 paused). This is not an enumeration of all
map tiles. Sixteen independent DB controls were selected across five sources;
four were present in checked tile neighborhoods, not proof that the other
twelve are absent from the layer.

| Reports | Fresh evidence or limit | Result on isolated candidate |
| --- | --- | --- |
| 102 | Exact BidExpert HTML: lease notice, 1 gallery image | API exposes 1 image; excluded by property-sale rule; no separate auction invented. Card may still appear in deployed tiles. |
| 103–105 | Official exact GIS HTTP 200, separate plots | Each source/writer/API trace supplies missing start Dec 7 17:00 and auction Jan 14 09:00, MSK. Jan 8 10:00 deadline and active status preserved. |
| 106 | Cloud transport failed; the Home catalogue card and its explicitly linked exact primary RAD lot both returned HTTP 200. The primary shows an open application window and minimum-price sale. | Source-shaped replay moves the deadline from 23 Dec 2026 to 11 Feb 2027, 17:00 MSK. A tender-start marker duplicated the application start; for this verified form it is not a separate auction. Preserve the historical value for audit without displaying it. Not in the GIS pilot. |
| 107, 108/109, 110–112, 114–116 | Eight «Торги России» cards. Prior exact #108 HTTP 403; no repetition or alternate route. October CDTRF evidence for #114 does not apply to another identity. | #110, #112, #114–116 marked for verification only in replay; a simulated #110 access refusal stays nonterminal. No new dates, address, cadastral or closure facts asserted. |
| 113 | Exact ARBbitLot HTML: building address, single CAD, explicit terminal state and public-offer period | Source → isolated DB/API replay confirms clean address and archived status; observed midnight clocks were explicit in the HTML, no separate auction. No independent point verification. |
| 117 | Exact BidExpert HTML: 5 images; link to exact GIS #118; two cadastral IDs | API exposes 5 images; second property clause no longer leaks into the displayed address and both IDs remain. Link and official MSK dates appear with the matching GIS evidence and remain separate rows. Browser image loading not verified. |
| 118 | Official exact GIS HTTP 200 | Start Dec 14 17:00 and auction Jan 21 09:00 restored, Jan 15 10:00 deadline preserved. |

Eight exact recent report cards (#102–106, #113, #117–118) were replayed
with verified first-party inputs or a source-shaped reproduction of the observed fields.
The eight «Торги России» cards remain without verified current source evidence. Coordinates are not accepted based solely on a stored point or CAD.
The GIS trace used the public fields transcribed from fresh Home responses,
not a dump of raw responses. All 21 observations, including one verified
not-applicable auction field, matched across normalization, stored evidence
and the map detail serializer on seven GIS cases (four recent reports,
two historical controls and one new non-reported control).

- Historical #67: official CANCELED with future original schedule, archive
  only from explicit current publisher status, not the timeline.
- Historical #70: official SUCCEED, known minimum-price form. Existing
  archive retained; no auction clock manufactured. Isolated writer check,
  not evidence that the ordinary scheduler selects an archived projection.
- Unreported GIS control: published source time MSK+4; UTC clocks converted
  to Moscow 05:00, 13:00 and 06:00 with the correct dates. The baseline
  stored deadline **presence**, not its exact value, was retained.
- Three published «Торги России» controls remained untouched. One stale
  control was flagged for review, not closure. No provider request after a
  refusal.
- BidExpert rendered public list: 10 verified individual lot IDs on page
  1 of 503. Legacy markup produced a false unverified-empty result. New
  bounded parser accepts the confirmed layout; unlabelled price/time remain
  evidence, not invented start/current price or time zone. Historical #52
  redirected to the generic catalogue and was not treated as a closure.
- AUSIB public read returned an HTTP 200 access interstitial. It is now
  classified as an access failure, not an empty page. Full source coverage
  was not independently confirmed.

## Before any write stage

1. Take and restore-verify the scoped preimage of #103–105 and #118, including
   exact identities, source and projection date fields/metadata and the
   current immutable map dataset. Confirm the same status, unchanged identity,
   source config and fresh official schedule; abort on drift. Keep status,
   eligibility, address, cadastre, GEO, images, reviews and original reports
   out of this date-only pilot.
2. Use a separate approved deployment. Start with those four exact GIS IDs,
   eight fields max, and no report-removal workflow. Compare source and map
   detail against official dates, ensure no membership changes, and validate
   unaffected controls. Do not rebuild tiles for detail-only dates.
3. A separate date-only rehearsal added exactly eight fields to the four
   GIS test rows, preserved their deadlines, status and GEO, and restored
   the isolated SQLite file byte-for-byte on rollback. The report-repair
   transaction test also restored projection, source, GEO and audit fields
   without changing original report text or review. On live failure, use the verified preimage and keep
   the last good map. Do not enlarge the pilot automatically.
4. Handle lease visibility (#102), RAD deadline and timing applicability (#106),
   terminal sale and address (#113), links and
   media (#117), GEO evidence and unavailable sources independently. Require
   exact proof and preview for each; no broad archive or recalculation.
