# Completion of real-estate source ingestion

Owner scope: every sale-of-real-estate lot from every platform, correct application
and auction dates, correctly located properties, and no completed sales on the
active public map. Vehicles, equipment and claims remain outside this scope.

## Corrections in this branch

- Refresh existing active publications before GEO and map publication; the old
  date task selected only already-published map members. Preserve bounded waves,
  durable ingestion leases, per-source access gates and date-only defaults.
- The scheduled task also records explicit freshly observed primary closures.
  Never close a sale just because its application or auction date is in the past.
  Keep before/after audit evidence, manual decisions, prices and source-run history.
- Remove terminal primary SourceLot statuses from API/map-builder and GEO work
  eligibility. Include primary status changes in the map input fingerprint.
  Use the same GEO population in P11; preserve the existing failure thresholds.
- Certify fresh exact closure removals through matching audit/proof identity,
  values and hashes. Preserve all unrelated publication coverage guards.
- Fill missing GEO inputs from the same exact detail fetch using the existing
  bounded repair service. Keep existing date/status/price metadata and protect
  reviewed, archived, duplicate and already located records during the final write.
- Parse current Alfalot Russian month names and the labelled auction start even
  when its cell contains a nested auction-settings table.
- Read ETPU/UTPL public-offer application columns rather than price-step dates.
  Respect the source server clock: observed ETPU UTC+5 differs from Moscow UTC+3.
  Do not publish the first price interval as auction_at. Preserve NISTP's explicit
  procedure type so public offers do not require an invented auction clock.
- A TLS health probe no longer resets cadastral API query failures. Successful
  connectivity is not evidence that an actual cadastral request succeeded.
- Bump map semantics to r14, requiring a newly built dataset after deployment.

## Live observations (11 December, Moscow time)

Trusted Home image: `b9f3bdb732b456218c49d93ff509b98147b6277b`.
Docker is currently available. Source/date and GEO workers are active; no worker
was interrupted for this repair. The current published r13 map has 34,847 points.

A bounded read-only 21-source QA found 14 previews and 7 blocked/unavailable
sources. This is a sample, not proof of complete catalogues. Additional exact
stored-publication reads confirmed Alfalot/ETPU/UTPL date defects, a closed
BidExpert publication still active in storage, and legitimate public-offer
periods without separate auction timestamps.

The saved live responses were replayed locally after the parser fixes:

| Source | Application start (Moscow) | Application deadline (Moscow) | Auction |
| --- | --- | --- | --- |
| Alfalot | 2026-11-18 15:00 | 2026-12-16 15:00 | 2026-12-18 14:00 |
| ETPU public offer | 2026-05-14 22:00 | 2026-07-02 22:00 | Not a separate auction clock |
| UTPL public offer | 2026-11-09 15:00 | 2026-12-21 15:00 | Not a separate auction clock |

These are observed examples, not current active-sale acceptance for these sources.
Public source responses are held outside the repository; regression fixtures use
small synthetic numbered cards and corresponding labelled table structures.

## Still required before claiming completion

- Full CI on the final branch head, protected merge, guarded exact-SHA rollout
  and independent Home/REG.RU/Cloudflare/P11/S5 acceptance.
- Complete source-specific catalogue passes, not previews; follow every verified
  paginator and retain non-reconciling behavior for unproven/changing catalogues.
- Drain the revised refresh/GEO queues and verify resulting fields and map
  membership. A queued task, a completed request or an existing coordinate does
  not prove correct source dates or precise property location.
- Resolve source access: the latest direct diagnostic got HTTP 429 from
  Electro-torgi, HTTP 503 from RTS, and TLS EOF from www.utender.ru. AUSIB's
  catalogue is reachable again. Keep explicit source access/cooldown gates.
- Complete the fresh isolated backup/restore and retain previous verified backups.
  The new 1,201,290,808-byte dump was created; verification is running at this entry.
- Re-audit historical GEO/status/link defects from the preceding integrity report.
  Do not relabel old coordinates as independently verified, fabricate dates,
  erase source history, or automatically split ambiguous canonical asset links.

The overall owner goal remains OPEN until these production results are proved.
