# GEO, data lineage and integrity audit

## Scope
This change implements Agent 4's read-only audit for GEO provenance, source/processed/canonical links and auction date/status invariants.

## Entry point
Call `bankrotai.services.data_integrity_audit.audit_data_integrity(session, batch_size=250, sample_limit=100)`.

Authorized operator entry point: `python scripts/data_integrity_audit_readonly.py --batch-size 250 --sample-limit 100`. It sets PostgreSQL transaction read-only or SQLite `PRAGMA query_only` before the audit and prints JSON.

The service:
- uses keyset pagination over ProcessedLot and SourceLot;
- uses SQL counts for table totals;
- loads only the current batch and one matching GEO snapshot per lot;
- uses a keyset-paginated two-integer duplicate-edge map and linear cycle traversal, bounded by `duplicate_edge_limit` (default 250,000);
- retains aggregate counters and bounded samples rather than full ORM tables;
- performs no provider requests and no INSERT/UPDATE/DELETE.

## Source / processed / canonical reconciliation

The report distinguishes:
- `source_without_processed`: SourceLot has no processed_lot_id;
- `source_processed_missing`: processed_lot_id points to no ProcessedLot;
- `source_identity_mismatch`: linked ProcessedLot has a different source_system or external_id;
- `source_canonical_missing`: canonical_lot_id points to no CanonicalLot;
- `processed_without_source`: no exact SourceLot identity is linked to this ProcessedLot;
- `processed_link_absent`: no SourceLot row points at this ProcessedLot;
- `processed_link_identity_mismatch`: a linked SourceLot belongs to another source identity;
- `source_wrong_processed_link`: the exact source identity is linked to another processed row;
- `duplicate_cycle`: a row is a member of a duplicate-reference cycle;\n- `duplicate_chain_reaches_cycle`: a row's duplicate chain leads into a cycle;\n- `duplicate_cycle_scan_truncated`: duplicate edges exceeded the configured safety limit, so cycle findings are incomplete.

Overlapping findings are intentional: they identify both sides of a broken relationship.

## SHA-256 evidence format

The legacy `verified_source_fields[field].sha256` is a digest of the reviewed evidence bundle. The original bundle bytes are not stored in SourceLot, so the audit does not claim it can recompute that historical bundle digest from the field value.

Newly written v3 field proofs contain:
- `proof_version=3` and the exact field name;
- source_system, external_id and source_url;
- the normalized persisted field value;
- `value_sha256`, recomputed over canonical UTF-8 JSON serialization of that exact value;
- `field_evidence_sha256`, recomputed over the field, source identity, source URL, observation timestamp, evidence-bundle digest pointer, normalized value and value hash;
- `evidence_sha256`, matching the evidence-bundle digest retained in `raw_data.repair_evidence_sha256`;
- timezone-aware `checked_at_utc`.

The audit recomputes both `value_sha256` from the current SourceLot field and `field_evidence_sha256` from the complete v3 field proof; it also checks the stored value, exact identity, URL, timestamp and evidence-digest pointer. A 64-character hexadecimal string alone is not proof. Legacy v1/v2 metadata remains unconfirmed until refreshed by a newly reviewed source-evidence operation; it is not silently promoted. SHA-256 here detects inconsistent or stale persisted evidence; it is not a digital signature and does not independently authenticate who published the source record.

## GEO provenance

New GEO snapshots record:
- source_system and external_id;
- the exact SourceLot id, when available;
- the exact resolver input fields (address, cadastral number, title, description and region), plus a fingerprint that the audit recomputes from those persisted values;
- field hashes and references to the source field proofs available at observation time;
- provider, method, confidence, query, normalized result address and validation attempts.

The audit checks:
- ProcessedLot and SourceLot identity/link;
- exact snapshot lot id, coordinates, source, confidence and observation time;
- provider/method/query and final successful validation attempt;
- for address geocoding, the query must match a source address or property-scoped title/description evidence; address-only confirmation requires street and house precision;
- for explicit source coordinates, coordinates are re-parsed from the persisted input address and compared with the GEO projection;
- resolver-input fingerprint against the persisted exact resolver inputs and current projection values;
- address/cadastral field hashes and proof references;
- cadastral, address, normalized, canonical and snapshot region claims.

Matching coordinates alone cannot produce `confirmed`. Historical snapshots without the new identity and input fingerprint remain partially confirmed or unconfirmed.

## Date and status semantics

Hard findings:
- application deadline precedes application start;
- publication timestamp is more than one day in the future;
- normalized source and processed statuses conflict;
- closed SourceLot/ProcessedLot is not archived;
- active/scheduled SourceLot/ProcessedLot is archived;
- closed SourceLot still has its active flag set;
- active/scheduled SourceLot has its active flag unset;
- archive timestamp is missing or stale relative to the archive flag.

Review candidates, not automatic invalidations:
- active source status with an expired application deadline;
- active source status with an auction timestamp more than one day in the past;
- scheduled source status with an auction timestamp more than one day in the past.

Auction date fields are naive Europe/Moscow wall-clock values in the current ingestion contract; the audit uses SourceLot.auction_timezone and falls back to Europe/Moscow for legacy rows. Active-after-deadline candidates require review against the relevant source's auction contract. They do not trigger status changes.

## Output grouping

The report includes issue counts and bounded row samples, grouped by:
- source_system;
- age bucket (source created_at or ProcessedLot last_update proxy);
- normalized status;
- issue type.

Samples contain internal row IDs and issue reasons only; raw addresses, contact details and raw evidence payloads are not emitted.

## Tests

- SQLite: `tests/test_data_integrity_audit.py`;
- GEO persistence / zero coordinates: `tests/test_geo_save_guard.py`;
- v3 source evidence and identity gates: `tests/test_verified_source_repair.py`, `tests/test_geographic_source_identity.py`;
- PostgreSQL: `tests/test_postgres_integration.py` (marked postgres; runs only with TEST_DATABASE_URL).

CI evidence must be checked against the exact PR head SHA. Do not report a test as passing until its corresponding workflow job has completed successfully.

## Production safety

No production data has been read or changed by this branch. The audit is read-only and does not repair, delete, backfill, reset circuit breakers, or access external providers.

Before any production execution, Agent 1 must confirm a restorable backup and restore rehearsal. Any repair requires a separate reviewed dry-run plan, state digest, bounded exact cohort, approval and rollback plan. Deployment and PR merge are not performed by Agent 4.

## Integration: provenance report version 3
`geo_provenance_lineage_confirmed` means the complete persisted v3 lineage is internally consistent. The raw first-party response was not stored, so independent verification of its digest is unavailable. The audit never promotes that result to `geo_provenance_confirmed` (reserved for independently rehashed primary-source evidence). Missing or inconsistent persisted evidence remains partially confirmed, unconfirmed or conflicting. No source body or personal data is copied into audit artifacts.
