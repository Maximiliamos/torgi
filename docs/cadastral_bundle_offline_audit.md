# Offline compound cadastral publication audit

This diagnostic is not wired into ingestion, GEO selection, P11 or map
publication. It performs no provider requests and writes no database. It
excludes paused TBankrot/Fedresurs aliases. Run on locally authorized saved
evidence only; outputs with proof fragments must stay local.

## Reproduction

- `python scripts/audit_cadastral_bundle_snapshot.py <frozen-snapshot-directory>`
  reads manifest.json, snapshot.jsonl and sample.jsonl; checks both digests and
  excludes paused sources. Only aggregates are printed. No production export
  is shipped in this repository.
- `python -m pytest tests/test_cadastral_bundle_audit.py -q`
  runs fictional examples with synthetic saved NSPD receipts.
- `audit_bundle(source=..., external_id=..., description=..., region_code=...,
  receipts=..., now=..., building_links=...)` in
  bankrotai.services.cadastral_bundle_audit returns per-object candidates and
  proof. Each receipt follows the existing nspd_evidence format (identity,
  timestamp, HTTP 200, response digest and saved body). Callers must independently
  establish trusted receipt provenance. The freshness window is 24 h; a stale
  receipt remains stale, not evidence of current geometry.
- `trace_processed_cadastres(...)` compares normalized numbers against
  caller-whitelisted exact source structured fields and retained descriptions.
  It only returns number/fragment hashes, roles and presence flags. The
  presence of a number does not verify its role or geometry.

## Frozen baseline and limitations

The authorized common snapshot at 2026-12-31 16:05:28 UTC contained 56,965
rows. 931 unique active source publications (2,743 processed cadastral
number links, not unique objects) had multiple processed numbers, no processed
address or point, and were outside the singular-cadastre GEO worker queue.
All 931 lacked a normalized source singular cadastral number and latest
saved GEO snapshot; 11 had cadastral-region conflict. No geometry is
verified on these flags. The other 920 have insufficient role/geometry
proof, not automatically recoverable points.

The same common sample contained 60 processed rows, 57 unique publication
keys; six overlapping bundle-only rows yielded 25 processed number links.
A separate authorized exact-ID, read-only transaction at 16:10:19 UTC
confirmed all six source/processed identities and unchanged source-seen
timestamps and number sets. All 25 links were present in the source
structured array; 11 were also in descriptions, but not individually
role-bound; 14 were structured values only. None had a retained exact
saved geometry proof. This explains the singular field absence for these
six rows without proving that all 931 have the same raw evidence. Before
and after, zero of those six publications acquired a verified point or a
new queue task. The diagnostic merely differentiates retained array evidence
from ambiguous description and missing geometry.

The historical list of 162 strong candidates was unavailable; overlap,
current geometry and whether historical points can safely be reused are
unknown. The snapshots' confidence and geometry-presence flags are not
substitutes for actual geometry evidence.

## Synthetic regression scenarios

| Scenario | Expected diagnostic |
|---|---|
| Whole premise plus land share | Separate premise candidate; share is not individual geometry |
| Plot plus building | Separate candidates, never averaged |
| Multi-address package | Distinct objects and addresses |
| Two premises in one building | Separate premise identities; explicit building-only fallback, not exact premise geometry |
| Region conflict | Ambiguous; no candidate point |

The method deliberately leaves multi-number unsplit clauses ambiguous and
never treats neighbor, encumbrance, quarter or organizer address as target
property proof. Provider kind, region, address and area conflicts are review
signals; area difference above the larger of 1 m2 or 5% is conservative
diagnostic uncertainty, not a legal tolerance. A premise's absent boundary
can be represented at BUILDING precision only when an independent explicit
premise-to-building cadastral link and saved building geometry corroborate
the same address and region. The module has no automatic publication-level
coordinate selection. All statuses are proposed diagnostic results, never
a claim of production repair.
