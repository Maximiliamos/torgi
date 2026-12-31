# Individual geometry canary for composite publications

## Production-facing read-only entry point

The GEO worker and map still use one publication projection; a lot containing
multiple distinct parcels/buildings must not acquire an invented centroid or
a pin selected merely because a first cadastral number was found. The new
bounded operator tool returns separately verified object points, with their
native publication association and a source description digest. It makes no
provider requests and changes neither queue state nor the existing point.

Run on an authorized database-bearing computer only:
    python scripts/geo_bundle_asset_canary.py ID1 ID2
    python scripts/geo_bundle_asset_canary.py ID1 ID2 --receipts trusted.json

1–10 exact IDs. The optional locally trusted receipt JSON is a map keyed by
the precise cadastral number, with the existing nspd_evidence format (provider,
HTTP status, exact number, checked_at_utc, raw response digest and base64).
Do not place receipts or tool outputs into Git; only the local authorized
operator should see them. Obtain them only from a normal permitted provider
path and verify provenance separately. SHA consistency alone cannot establish
trustworthiness.

No receipt: each independently identified object remains awaiting evidence.
With receipt: each checks its exact number and kind, role, region, address/
area where available, fresh digest, singular feature and valid geometry.
Only land/building exact-object geometry is eligible in this conservative
canary; no shares, approximate result, premise substitution or merged centroid.
The result distinguishes verified individual objects from unresolved objects.
Even all_objects_verified does not authorize publication-level coordinates.

## Current evidence and reproducible bounds

On the unchanged 931-ID frozen cohort, a read-only native source reconciliation
found 762 rows with matching arrays and consistent known regional codes, 164
with missing/conflicting region, and 5 changed/unverified. Among the 762,
a broad role-clause prefilter yielded 55 complete-role candidates, 52 partial,
655 without a role signal. These are screening counts, not verified geometry.

A stronger native-role audit of 11 two-number examples identified 10 exact
land+building pairs, with one unknown-kind exception. Five proposed genuine
two-object cases include four Torgi Russia publications and one BidExpert
publication. These ten object identities remained without saved verified
geometry at the before check. A bounded independent provider check must
respect current access policies and circuits; the script accepts the resulting
trusted local evidence but never substitutes an unverified point.

Synthetic independent receipts prove 0 -> 2 individual points on the same
publication; expired/incorrect/duplicate receipts do not establish complete
evidence. No production coordinates, map points or queue states change.

The exact five native examples were rerun through the new selected-ID
production-facing entry point in a read-only transaction against the same
current source identities: all five returned awaiting_object_evidence, with
10 exact separately typed land/building candidates and zero points. An NSPD
policy check did not return a parseable robots.txt (HTTP 200 HTML). No direct
cadastral API requests were made. Therefore the real-data before/after remains
0 -> 0 verified object points pending trustworthy independent receipts, not a
claim of successful live geocoding.
