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

## Supplemental historical control (not independent accuracy)

The common 60-row sample is unchanged. A separately selected operator replay
cohort can identify historical controls without claiming the primary response
bytes are available. Read-only selection: use the indexed operator audit log,
at most 100 recent replay receipts, then at most 20 exact publication bindings,
then at most 25 snapshots per projection. Run in a repeatable-read read-only
transaction with a 12-second statement timeout. Exclude TBankrot/Fedresurs.

```sql
WITH recent AS MATERIALIZED (
 SELECT id,entity_id,created_at,metadata_json
 FROM audit_logs WHERE user_id='operator' AND action='verified_current_nspd_replay'
 AND entity_type='lot' ORDER BY id DESC LIMIT 100
), cohort AS MATERIALIZED (
 SELECT DISTINCT ON (p.id) p.id,p.source_system,s.id AS source_id,
 r.id AS audit_id,r.created_at,r.metadata_json->>'response_sha256' AS receipt_sha256,
 p.cadastral_number=s.cadastral_number AS exact_source_cadastre
 FROM recent r JOIN processed_lots p
 ON p.id=CASE WHEN r.entity_id ~ '^[0-9]{1,9}$' THEN r.entity_id::integer END
 JOIN source_lots s ON s.processed_lot_id=p.id
 AND p.source_system=s.source_system AND p.external_id=s.external_id
 WHERE p.source_system NOT IN ('tbankrot','tbankrot.ru','fedresurs','fedresurs.ru','efrsb','efrsb.ru')
 ORDER BY p.id,r.id DESC LIMIT 20
)
SELECT c.*,g.id AS snapshot_id,g.geo_source,g.geo_method,g.observed_at,g.source_checked_at,
 g.geometry_json->>'type' AS geometry_type,
 g.metadata_json->>'verified_response_sha256' AS snapshot_receipt_sha,
 g.metadata_json ? 'raw_response' AS raw_response_key
FROM cohort c CROSS JOIN LATERAL (
 SELECT id,geo_source,geo_method,observed_at,source_checked_at,geometry_json,
 metadata_json::jsonb AS metadata_json
 FROM lot_geo_snapshots WHERE lot_id=c.id ORDER BY observed_at DESC,id DESC LIMIT 25
) g ORDER BY c.id,g.observed_at DESC;
```

Save as local metadata JSON array. For exact pairs with one Photon snapshot and
one Polygon/MultiPolygon NSPD snapshot whose stored hash matches the audit
receipt, read only those snapshot IDs (max. 40), in another read-only transaction
with statement timeout. Select id, lot_id, geo_source, geo_method,
Photon-only centroid_lat AS lat and centroid_lon AS lon, NSPD-only
geometry_json AS geometry (max 512 KiB per polygon), and metadata_json
->>'verified_response_sha256' AS receipt_sha256. Keep geometry outside Git.

```text
python scripts/describe_geo_retained_control.py control-metadata.json control-pairs.json
```

This uses the stored normalized WGS84 contour, checks the exact publication and
receipt binding, and compares only paired retained Photon points. Interior,
outside, boundary and unavailable are descriptive states, not correctness
labels. It cannot establish the original raw receipt bytes, past input identity,
or that the property did not change; it never issues an independent judgement.
The operator originally validated raw receipt/source identity before replay,
but the replay log and digest pointers alone cannot re-verify that evidence.

In the bounded 31 Dec 2026 audit, the 20 exact GIS Torgi publications came from
one prior replay on 20 Nov 2026 00:28:33 UTC. All 20 matched the source cadastral
field and retained operator SHA pointers; 40 normalized snapshots (29 NSPD,
11 Photon), 10 publications with matched polygon receipts, 11 with Photon
history, five in the exact intersection. Two retained Photon points were inside,
three outside the retained NSPD contour. Fifteen publications lacked a matched
paired polygon. No original response bytes were supplied for review; no
independent truth or absolute accuracy is claimed for any of the 20.

The five paired Photon snapshots were observed on 17 Nov 2026 around
18:00–18:07 UTC, with no independent source-check timestamp; original NSPD
receipt checks were on 19 Nov 2026 at 03:18–18:58 UTC, replayed 20 Nov.
These are historical address-method points against later cadastral-method
contours, not simultaneous observations or independently established
parcel/building/premise precision. The geometry comparison does not establish
which publication asset was represented by the address point.
