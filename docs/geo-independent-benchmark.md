# Independent saved-response GEO benchmark (dry run)

This audit complements `scripts/compare_geo_shadow.py` (which compares two
snapshots but does not establish external truth). It never calls a geocoder,
reads a DB directly, alters queue/P11/mapping or accepts a result for publication.
Keep all real response evidence, documents, input JSONL and reports outside Git.

## Shared sample, no independent truth

Use the exact agreed `sample.jsonl` and `manifest.json` from the GEO loss audit.
The sample contains publication/processed IDs, asset input fields and a list of
retained snapshot IDs. Export metadata in a read-only transaction at the named
IDs only (not a broad provider scan). For example, in existing operator SQL tools:

```sql
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '20s';
SELECT id, lot_id, geo_source, geo_method, observed_at, source_checked_at,
       metadata_json->>'verified_response_sha256' AS verified_response_sha256
FROM lot_geo_snapshots
WHERE id IN (/* exact IDs from frozen sample.stored_snapshots */);
ROLLBACK;
```

Save the result as local metadata JSONL; do not export coordinates, raw bodies
or irrelevant rows. `prepare` validates exact ID set, projection, provider and
time against the sample. It uses the latest *retained selected snapshot* per
provider/method; this is not evidence of all original candidate responses.
A source-private external ID may be omitted when exact positive source_lot_id
is retained. The adapter hashes input fields and assigns one publication-bound
unresolved object slot; it does not split multi-property lots or deduplicate
by address/coordinates/cadastre. Distinct verified physical identities are not
available unless supplied by the independent reviewer. Settlement stratification
uses explicit city/full rural terms only; otherwise `unknown`.

```text
python scripts/prepare_geo_independent_sample.py sample.jsonl metadata.jsonl manifest.json > independent-input.jsonl
python -m bankrotai.services.geo_independent_benchmark independent-input.jsonl --methods nspd:cadastral,nspdmps:cadastral,photon:address,ik12_cadastral:cadastral,nominatim:address,reestr54:cadastral,yandex:address > independent-report.json
```

Use UTF-8 for both files. Windows PowerShell redirection may require
`$env:PYTHONIOENCODING='utf-8'` and `Set-Content -Encoding utf8NoBOM`.
The report lists exact object keys, internal IDs, hashed external references and
input/evidence SHA, observation time, per-method reason, region/asset/settlement
strata, five examples, and cumulative gain on the same cohort. A hash of stored
metadata is not a hash of original provider response bytes. Even if an original
response SHA pointer exists, missing bytes or unverified independent truth
remain missing; do not treat a previously accepted high-confidence point as
truth. `checked` means a retained observation was available, not that it was
validated. `verified_judgements` counts independently adjudicated correct or
false responses. Missing saved data is not a provider miss. Unknown accuracy
is not 0% accuracy, and zero independently proved gains is not a forecast.

## Preparing truly independent control cases

An examiner may prepare input JSONL rows manually from prior retained official
property coordinates/boundaries, reviewed survey evidence, or exact verified
primary receipts independent of the method being evaluated. The evaluator
cannot verify provenance of an examiner's metadata itself: first validate source
receipt identity, date, raw bytes SHA and exact object ownership; reject unclear
or stale evidence. For NSPD receipts, use the existing `nspd_evidence` and
`verified_current_nspd` evidence/ownership checks in a read-only context, never
apply. NSPD, NSPDMPS and Reestr54 are conservatively treated as one registry
family, and Photon/Nominatim as one OSM family. None can validate its own family.
Do not derive truth from the same tested/successful geocoder or database approval.

The schema for each row:
- `object_key`, `input_sha256`: SHA-256 strings bound to exact object and input.
  Use `object_identity_verified=true` only for a reviewed exact physical object.
  A publication with two independently identified properties may appear in two
  different object-key rows; different apartments in a building remain distinct.
- `observed_at`: ISO timestamp with timezone; `publications`: array of
  `{source_system, external_id, source_lot_id?, processed_id?}`. Reference the
  same `source_lot_id` consistently; all excluded sources remain excluded.
- `region`, `settlement_type`, `asset_type`: bounded lowercase codes.
- `truth`: null, or examiner-reviewed `{kind, origin, reviewed:true, object_key,
  checked_at, evidence_sha256, identity_sha256, level, locality_sha256?,
  street_sha256?, geometry? or point?}`. Kind/origin pairs: `official_publication`,
  `reviewed_survey`, or `verified_primary_receipt` with exact provider name.
  Geometry must be reviewed-valid Polygon/MultiPolygon WGS84 GeoJSON with
  explicit `crs:"EPSG:4326"` and closed rings; points are `[lat,lon]`.
- `answers`: keyed by `provider:method`; raw saved observation contains
  `{state:"single" or "no_match" or another ambiguity status,
  raw_response_retained:true, object_key, input_sha256, checked_at,
  evidence_sha256, point?, level?, identity_sha256?, locality_sha256?,
  street_sha256?}`. Do not assert single when multiple raw candidates are
  ambiguous. `stored_selected` explicitly means normalized snapshot only.
  Precision levels are `parcel`, `building`, `premise`, `street`, `locality`.

A correct object requires matching independent identity, precision and strict
interior of its independent polygon (holes excluded) or the exact independent
point. A point on the boundary, coordinate disagreement without geometry, or
building-only evidence for a premise is not automatically correct. The auditor
reports wrong locality/street, locality-center fallback, lat/lon-swapped and
out-of-polygon evidence separately. No distance/radius matching or averaged
point is allowed as exactness proof. Each method has mutually exclusive
outcomes: correct, false, explicit missing, ambiguous, no independent truth,
missing saved response. Supplemental raw-response and independent truth counters
are not additional outcomes. The CLI is bounded to 2,000 rows, 30 methods,
64 MiB input, 512 KiB row, and 10,000 polygon vertices. Reject malformed data.

Run the synthetic tests, not real data in Git:

```text
python -m pytest tests/test_geo_independent_benchmark.py -q
```
