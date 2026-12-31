# Read-only catalogue reconciliation

Purpose: explain exactly which stage has evidence, not change a parser, queue,
status, archive decision, filter, or map. TBankrot/Fedresurs are excluded.
The existing sale_coverage report remains the source of its existing metrics.
This offline report checks the saved journal's cursor, filter, checkpoint,
scope, ordinal, pagination and identities, and joins only exact publication
keys to a separately timestamped read-only active-map snapshot. It never
labels a missing active ID as a DB deletion: it can be inactive, absent,
outside scope, or unavailable because an identifier was sanitized. Canonical
lot groups and map points are not cadastral parcels or counts of buildings.

## Reproduce

1. Use the current project environment and the PostgreSQL reader:

   ```powershell
   Get-Content scripts/catalogue_journal_export.py -Raw -Encoding UTF8 |
     docker exec -i bankrotai-home-ingestion-worker python - |
     Set-Content -Encoding UTF8 journal.jsonl
   ```

   The exporter opens a PostgreSQL repeatable-read, read-only transaction
   and sets a 45-second query timeout. It exports the most recent
   full-walk run per registered source and up to ten resume parts, with a
   start/end timestamp marker, limited public identifier charset, hashed
   cursors and filters, and only row outcomes. It includes no card text,
   attachments, personal details, URLs, or database changes. A missing
   receipt or unsafe identifier is unknown, not zero lots. It does not
   read external sites. Keep these output files private/local.
2. Use the separately frozen GEO manifest and snapshot that include
   `snapshot_sha256`, `snapshot_at_utc`, `map_dataset`, `rows` and
   exact active source/processed/canonical identities. The input hash and
   row count must match; duplicate exact known keys fail closed. Masked
   IDs are counted separately and never substituted by titles/addresses.
3. Run the actual offline entry point (with project installed or
   `PYTHONPATH=src`):

   ```text
   python scripts/catalogue_reconciliation.py --journal journal.jsonl
     --manifest manifest.json --snapshot snapshot.jsonl
     --electro-directory path/to/saved/electro-torgi.ru
     --historical-inventory path/to/inventory.json --output reconciliation.json
   ```

   Put the command on one line or use your shell's line-continuation syntax.
   The Electro inputs are optional; the output file must be new.
   Historical inventory is the local seven-column positional JSON, with
   only page, procedure identifier, individual identifier and opened flag
   read by comparison. Saved HTML is parsed by the same source parser,
   without a network connection; it is never copied into the output.
   Raw native IDs and normalized publication IDs cannot be subtracted
   without a proven mapping. A clean journal is not independent proof of
   complete inventory; no independent same-time target set is provided.
   Per-publication evidence gives source/ID, journal run and ordinal,
   observation time, outcome and matched active snapshot state. For
   unopened procedures, only position counts and listing hints are known;
   individual IDs are not fabricated.

## Reproduced saved sample, 31 December 2026

Listing captures span approximately 29 Dec 22:26 to 30 Dec 05:08 UTC.
These are file modification timestamps, not immutable provider receipts.
The last saved page has the actual terminal selected-status structure,
but this does not prove contemporaneous uniqueness of the live catalogue.

- 13 listing pages, 188 unique procedures, 262 declared lot positions;
  85 saved procedure documents, 152 individual native IDs, 110 positions
  without individual IDs. 104 of those 110 have only vehicle listing hints;
  six are in procedure ztpp-43317 (page 4), not confirmed non-property.
- Exact same historical position counts and known IDs: 93 opened flags in
  the older local inventory, 94 saved individual cards now; the one additional
  card is electro-torgi.ru:otpp-43117-38946. No historical saved IDs missing.
  Running today's parser on the same historical opened set confirms
  63 eligible property publications vs 64 on the 94 cards.
- Outcomes across the 152 known IDs: 64 confirmed eligible property,
  22 explicit exclusions (10 share/heritage, eight car, three receivable,
  one completed), 55 unopened (40 vehicle hint, 14 other, one property
  candidate), five individual parser rejections, two procedure-level
  unverified IDs, four review without explicit exclusion proof.
- GEO snapshot at 2026-12-31T16:05:28.338082Z, map dataset
  20261231T154216817354Z-r19: all 64 confirmed exact eligible publication
  IDs join active DB rows and 64 distinct canonical lot groups; 42 are
  represented by map points. The other 22 have missing GEO according to
  the frozen snapshot (14 validation/terminal, six no match, two ambiguous).
  No confirmed-property import loss in this sample; other positions remain
  unproven. Do not combine this capture with journal timestamp as if same time.
- Separate journal read at 2026-12-31T16:12:56.922948Z: 26 sources.
  Alfalot, Vertrades and ZakazRF have structurally clean latest chains
  but no independent target inventory. GIS Torgi has 607 journal batches representing exactly 1,825 native
  subpage receipts (no missing receipt count): 181 unproven native count
  or pagination, 97 uncertain/quarantine batches, 62 boundary-overlap
  receipts, 114 expected repair repetitions, 910 repeated normalized
  occurrences in scope. Batch ordinals advance by represented pages; do
  not call this a missing-page gap. Native raw IDs 17,057 versus
  normalized 15,496 are not a proven loss count. BidExpert has a terminal
  marker with next cursor. Ausib has one repeated identity; Roseltorg
  has 38. These are diagnostic observations, not proven missing lots.
  Electro, RTS and uTender lack a saved full-walk journal in this extract;
  Sberbank-AST latest full walk failed with no pages. Akosta 219 journal
  rows and 59 active-snapshot rows have unavailable/sanitized exact key;
  not evidence of their disappearance.

Five exact public identity examples (not title/address/attachment data):

| ID | Saved input/stage | Outcome / next evidence |
| --- | --- | --- |
| electro-torgi.ru:otpp-43117-38947 | procedure link, no individual file | property preview candidate, unresolved; exact card required |
| electro-torgi.ru:oaof-43373-39334 | individual card | category unresolved, no safe exclusion |
| electro-torgi.ru:oaof-43289-39196 | individual card | structured type contradicts description; exact classification review |
| electro-torgi.ru:oacf-43325-39251 | procedure link | exact schedule missing/invalid, procedure not verified |
| electro-torgi.ru:otpp-42764-38374 | procedure link | lot status differs from active procedure, identity/status review |

The report is evidence for prioritizing later authorized parser/GEO
investigation, not permission to requery providers or mutate live data.
No saved HTML, raw journal, snapshot or individual report is committed.
