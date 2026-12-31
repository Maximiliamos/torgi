# Paired GEO benchmark: common denominator

This extends the offline independent audit, not the live GEO pipeline.
Individual method counts are not comparable if the methods were examined on
different verified objects, or one truth or response is stale. Compare every
pair only on the same exact physical object, with a common independent truth
source separate from both tested families, and precisely the same requested
object type (parcel/building/premise/street/locality). A result that fails the
requested precision is still evaluated as an ambiguous or false result; it is
not silently dropped to improve the method's performance.

Run on the existing local prepared JSONL (no data writes or network requests):

```text
python -m bankrotai.services.geo_paired_benchmark independent-input.jsonl --methods nspd:cadastral,nspdmps:cadastral,photon:address,ik12_cadastral:cadastral,nominatim:address,reestr54:cadastral,yandex:address --max-age-hours 168 --max-skew-hours 24
```

The age window is deliberately explicit and is an audit parameter only, unrelated
to production provider policies. Every truth and provider check must precede the
snapshot cutoff, lie within the age window, and all three must lie within the
pairwise skew window. Report a matrix of paired outcomes (including explicit
no-match and ambiguity), with common denominator and first decisive reason for
each blocked row. Missing saved bytes are not a provider failure. No method
ranking/accuracy claim is generated. All real evidence stays locally; the
report contains short hashed object references, not addresses or coordinates.

Required next evidence **for each object**, before any comparative judgement:

- Reviewed single physical-object identity, not just publication ID; exact
  source asset linkage, identity digest, type and precision. For bundle lots,
  evidence must select the particular constituent without guessing.
- Independent official property/survey evidence with retained original bytes,
  SHA-256, reviewer identity/validation record, correct WGS84 geometry or exact
  point, and source check timestamp; not an acceptance or provider-family proxy.
- Original response bytes and SHA for both methods, exact same canonical input
  digest and target precision, request/response time, explicit no-result or all
  candidates. An examiner must verify raw bytes and input and truth provenance;
  this offline evaluator only checks the attestation metadata and cannot
  authenticate supplied evidence itself.
- Add row-level `target_level` plus `requested_level` to each preserved method
  observation; these must be reviewed/recorded from actual input. Existing
  `stored_selected` entries cannot be upgraded to raw evidence.

## Frozen 31 Dec cohort

The previous #1645 prepared input was reused unchanged (60 publication-bound
slots, 97 retained normalized snapshots, 26 selected slots; zero independently
verified physical-object identities). Local CLI run: 21 method pairs, each with
60 slots, 0 eligible paired observations, 60 identity-unverified per pair. This
does **not** mean all providers failed or have zero accuracy. Five anonymized
reference examples (short SHA prefixes, first decisive reason all
physical_identity_unverified): a45d759be448, 2889491932a3, e5b9819047b8,
60ca85043852, 663be4cc6a57.

Separate historical GIS control: the five Photon points compared with retained
NSPD geometry (two inside, three outside) remain descriptive agreement only.
Their November observations have noncontemporaneous source timestamps, raw
response bytes are missing, and the exact requested asset precision is not
established. Do not import these five as verified independent benchmarks.

Synthetic regression: exact independent parcel identity and matching precision
allows a paired correct/false result or paired explicit miss. Unknown identity,
same-family truth, mismatched requested precision, stale/future observation,
absent raw response, and noncontemporaneous observations each fail closed.
