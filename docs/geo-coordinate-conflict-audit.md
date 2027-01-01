# Independent retained coordinate conflict audit

This standalone offline audit is a review aid, not an accuracy test or
automatic coordinate repair. It neither reads a provider nor modifies DB,
map, P11, queue, source settings or archives. No production entry point uses
the module. Excluded TBankrot/EFРСБ publications are rejected. Keep real
snapshots and reports private and outside Git.

## Input contract and denominator

Use one bounded read-only snapshot of the full selected same-KN conflict
groups. Do not sample arbitrary individual donors from a group. Manifest
JSON has schema_version=1, complete_group_scope=true, snapshot_at (timezone
aware ISO UTC), snapshot_sha256 (exact JSONL bytes), and group_counts
{normalized four-part cadastral number: number of included projection
memberships}. The collector must establish complete membership in the
selected bounded groups and preserve an explicit selection/reconciliation
description. No global coverage claim from a selected group cohort.

One JSONL row is a current projection membership in an exact KN group:

- cadastral_number is the group's exact normalized KN. source_cadastral_number
  is the exact native asset field; cadastral_numbers lists ALL property KNs
  in the publication. Do not take the first number from a multi-asset lot.
- processed_id, source_lot_id, source_system, external_id_sha256: exact
  isolated publication binding. The same projection can be a member of two
  groups but a repeated (KN, processed ID) fails. Unique publications are
  counted by source + external ID digest, not by the KN, canonical ID or
  coordinate. Distinct sales of the same property remain distinct.
- region_code, source_region_code, address_region_code (only explicit source
  region), active, source_active, source_archived. Region mapping uses stock
  cadastral district translation rather than assuming the first two digits
  are always the canonical region. A bounding envelope is only a sanity check.
- source_identity_proven and source_identity_evidence_sha256,
  role (parcel/building/premise), role_proven and role_evidence_sha256: retain
  exact source/role proof pointers only after separate examiner review.
  Absence or an unverified inferred title/category does not establish role.
- point [lat, lon], explicit crs EPSG:4326, provider/method, geo_precision,
  geo_cadastral_number, current_snapshot_bound, snapshot_id, observed_at,
  source_checked_at, needs_geo_check, input_sha256 (recomputed actual current
  input), stored_geo_input_sha256. Exact current snapshot/identity/precision
  and timing must agree; an accepted confidence score is not proof.
- Optional geometry: normalized WGS84 Polygon/MultiPolygon GeoJSON with
  explicit crs, geometry_bound true only for the exact matching retained
  snapshot, geometry_sha256 is SHA256 of its canonical compact sorted-key
  UTF-8 JSON, and optional raw_response_verified/raw_response_sha256 if an
  examiner actually verified the retained original bytes. A hash pointer
  does not establish availability of raw bytes. Geometry without matching
  hash, identity and CRS cannot establish containment.

Unknown or absent evidence is never filled from neighbor publications or
majority-points. Geometry containment is descriptive (inside/outside/boundary),
not a claim that a cadastral boundary itself is correct or current. Distances
are haversine metres, not a threshold for a correct point or deduplication.
The auditor records observation age rather than preferring a newer point
without evidence. It makes no automatic choice from any disagreements.

Run:

    python -m bankrotai.services.geo_coordinate_conflict_audit cohort.jsonl manifest.json > report.json

Limits: 5000 memberships, 50 per exact KN, 512 KiB per line, 64 MiB total.
Malformed or nonfinite JSON, repeated membership, mismatched hash/count,
unsupported/excluded source, absent complete scope all fail closed.

## Interpretation and triage

The output separates unique cadastral groups, unique projections and
publications, group memberships, pairwise comparisons and identical/different/
unavailable point relations. Pairs distinguish contradictory region claims,
different or unproven asset scope, stale/unknown identity/precision, equal
coordinates, different coordinates compatible with both retained contours,
different coordinates with containment disagreement, and different points
with identical independently established asset binding. Point agreement
never proves correctness. A newer point or a majority is never chosen.

An exact invalid coordinate, explicit region conflict, coarse region-envelope
mismatch or point outside its own hash-bound retained contour creates a
**review-hold candidate only**. It is not proof of the correct replacement
and not permission to modify/remove production points, reviews, lots or
snapshots. Unknown precision/identity and incompatible points also require
manual review but are not converted to definitive erroneous coordinates.
To act later, re-read exact current lot/primary source/status/input/receipt
and compare independent primary evidence, preserve old point and immutable
history, and use ordinary approved GEO persistence/validation. Default
operational state remains unchanged.

Synthetic tests cover equal/different points, duplicate exact publication
identity, separate sales, multi-group membership, shared retained contours,
outside points, incorrect region and unit/parcel scope, stale inputs,
missing proof, malformed CRS and incomplete group scope. No actual parcel
coordinates are committed.

## Shared collector adapter

The consolidated_geo_proof_v3 export has one manifest row, target/donor rows
and conflict_group rows with exact active_conflict_ids and
active_scalar_conflict_ids. Only the full active/current conflict members are
selected; historical donor rows outside those groups do not expand the
current denominator. The adapter streams the same local snapshot twice,
verifies the exact SHA on both passes, checks both group/publication counts,
requires complete member rows and exactly one matched current receipt for proof, and rejects inconsistent duplicate target/
donor records. No new database query is made.

    python scripts/prepare_shared_coordinate_conflicts.py shared.jsonl --expected-sha256 <verified_sha> cohort.jsonl manifest.json
    python -m bankrotai.services.geo_coordinate_conflict_audit cohort.jsonl manifest.json > report.json

The collector's PostgreSQL lat/lon fields are WGS84 by the application
storage contract; this does not establish the original provider CRS or the
correctness of the original point. The adapter converts database UTC-naive
timestamps explicitly to UTC. It only uses the exact KN-specific retained
role receipt and matching cadastral field proof digest when present. Neither
a title/category alone nor a method called cadastral is elevated into an
exact provider object precision. Absent explicit provider precision stays
unknown. The shared collector intentionally omits actual geometry, so no
live containment judgement is possible from a geometry type/hash alone.

## First shared offline run: 2027-01-01

Exact v3 shared snapshot at 01:07:59 UTC, deployed revision 47bcb03f,
source snapshot SHA cfefd5f229a5cc84cded9aaa6a49baad257111a581d932b2c7eae8353aa8fbe4.
The bounded auditor limit is 5,000 memberships; the actual 3,751 memberships
fit without sampling. All 1,746 active same-KN groups contained unequal
stored point tuples, representing 3,600 unique publications/projections.
The stricter exact scalar subset was 1,665 groups / 3,550 publications.
These are not all independently proven property conflicts or necessarily
currently published map markers.

Of 2,304 pairs, 1,984 had incomplete identity/point provenance and 320 had
distinct/unproven asset scope; 268 pair point tuples were identical within
groups with other disagreements. All 3,600 lacked complete exact native
field/point precision evidence. No actual contour bytes were exported.
Retained digest comparison of two polygon-type snapshots is descriptive:
1,024 pairs shared a polygon digest, 24 had differing polygon digests, and
215 compared a polygon to a point or absent geometry. No exact containment
or independent error adjudication follows from this.

The offline source-semantic review union was 91 unique publications / 70
KN groups: 41 explicitly negative stored source-sale flags, 41 conflicting
asset-address claims, and nine primary subject conflicts (mutually exclusive
in this snapshot). These are prioritized review candidates, not verified
coordinate errors or authorization to alter the map. The historic user
count of 90 cannot be reconstructed from this snapshot without its original
criterion. Descriptive distance thresholds are not a substitute: groups /
publications with a pair exceeding 100 m: 266/561; 1 km: 80/171; 5 km:
50/104; 10 km: 39/77. No threshold is chosen to reproduce 90.

The full local report had zero independently supported coordinate
review-hold candidates from invalid/contradictory region or own contour
proof; unknown provenance still requires review. No replacement selected
and no lot, point or snapshot deleted. All data stayed outside Git.
