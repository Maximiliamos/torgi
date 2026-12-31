# Offline Russian address structure audit

This is a dry-run extension of the existing address-candidate/precision helpers.
No production caller imports it. It does not modify Photon, Yandex, provider
limits, queues, deduplication, selected coordinates, ingestion, or map state.

## Reproduce

Use the *same* private sample and manifest as the GEO diagnostic. Do not commit
either file, the report, source documents, or personally identifying data.
From an isolated checkout with the project installed (or `PYTHONPATH=src`):

```powershell
python scripts/audit_address_structure.py PRIVATE_SAMPLE.jsonl --manifest PRIVATE_MANIFEST.json --output PRIVATE_REPORT.json
python -m pytest tests/test_geo_address_structure.py tests/test_geo_address_fallbacks.py tests/test_geo_feature_precision.py tests/test_geo_property_address_evidence.py -q
```

The manifest validates the input SHA-256 before analysis. The standalone
entrypoint also accepts JSONL records with `snapshot_at`, `source`,
`external_id` (or stored `source_lot_id`), optional `object_id`,
`address`, `region_hint` and exact native `field_label`. Only the exact
property label is eligible for an object-address candidate; generic address
fields and separately labelled debtor, organizer or inspection addresses are
not upgraded. `labeled_address_roles` preserves exact clauses separately.
TBankrot and Fedresurs are ignored before all counters.

Each report record includes the original input and component evidence, legacy
query/house/street/locality results, scoped structured variants, reasons for
withholding, and a **conditional** object-role forecast. An exact address
candidate does not establish a geocoding result or object identity. A building
variant stripped of the unit is explicitly building-only. A cadastral quarter
is an area, never a property point. A landmark/distance is not a house number.
Different slash/corpus/building/letter/unit/locality/plot values remain distinct.
The reported possible legacy street/number signature collisions are not
observed database merges; independent evidence would be needed for that.

## Common-sample checkpoint

Snapshot: 2026-12-31 16:05:28.338082 UTC, main efafa3ea.
Sample SHA-256: 4e661a8e3db5f919fae4e781adbec7301c4b18bae34b15b7b943d2ca5fe7255d.
60 stored publication rows, 60 distinct source-lot IDs, 60 processed IDs and
60 canonical IDs (not independently verified physical objects), 56 non-null
native source/external keys, or 57 including the single null-key group for
four rows without native external ID; 15 sources.
25 saved extracted property-address candidates; 35 omitted as uncertain.
Before: 25 nonempty legacy query sets; 24 legacy number tokens.
After: 15 conditional structured address candidates; 45 withheld, including
35 absent inputs. There is no confirmed native role label on this sample,
so **0** unconditional exact-object address candidates. This is a structural
forecast only, not an improvement in production or a geocoder accuracy measure.
No actual legacy signature collision was observed in this bounded sample;
separate synthetic regression tests demonstrate that house-only matching can
collapse distinct letters, premises and parcel/house types. Another synthetic
test reproduces the existing property-address evidence helper selecting one
of two conflicting source claims for slash vs corpus, building vs corpus, and
the same street/number in different localities. It already refuses 12А vs 12.
The offline consensus helper originally refused all four conflicts without changing the
production helper. Integration with #1652 corrects that production defect; the
combined regression tests now require all four conflicts to be refused by both
helpers. The preceding counts and findings describe the original frozen audit,
not a new production repair measurement. Actual address
examples and per-record evidence remain in the private local report.

The parser intentionally withholds unlabelled numeric tokens, mixed/unknown
fields, ambiguous street-district combinations, region conflicts, unmatched
compound locator text and multiple candidate values. It retains them for review.
