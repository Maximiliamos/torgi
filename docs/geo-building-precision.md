# Explicit building-level GEO for a unit sale

A valid house locator helps a bidder see the building, but does not prove an
individual apartment, room, parking stall, parcel or its boundary. Existing
house-level GEO is not relabelled. New building-only observations reserve the
existing projection/snapshot confidence code `building` (like `locality`)
and retain provider confidence separately in the native proof. There is no
schema migration.

The new save gate is publication-bound: primary unit subject, no cadastral
identifier anywhere in the retained property inputs, no mixed sale, exact
active SourceLot identity and matching title/description/address/region,
independently extracted property address, and actual native local Photon
building feature (country, state, settlement, street kind/name, full house
including suffix, OSM type/id/value, returned point). The standard locked GEO
writer stores its source/input hashes, native evidence and `geo_method=address`.
No pre-existing point is overwritten by this special path. It cannot inherit
the point from a different promoted publication. Input changes invalidate the
point through the existing ingestion path. Missing or stale matching snapshots
cannot supply a building-specific detail label. The known cadastral apartment
and mixed/medical cases are not building-only candidates.

The map tile and API expose additive `geo_precision=building` only for the
explicit reserved marker; the map shows the localized scope warning. Old
high/medium and unmarked tiles remain compatible and unchanged. The tile input
fingerprint includes precision. Reliability exposes the subset
`all_sales_building_only`; batch completion exposes `building_geocoded` and
separate outcome `photon_building`. The aggregate point count means mapped
locations, not proven cadastral objects. Normal P11 pending checks use current
coordinate/hash state; the building point is not repeatedly retried unless
inputs change. The exact cadastral retention and historical restoration paths
require high-confidence authoritative cadastral evidence and cannot use this
marker.

The two fixtures represent observed house identities for Torgi Russia
7323359 and 7381489 (no unit-level identity). Their OSM building value in
fixtures is synthetic because that field was omitted from the sanitized
retained benchmark. A real save must obtain fresh local Photon native feature
evidence in a coordinated bounded test, through search_by_address with
allow_nominatim=False, then use the standard hash/lock-bound save path. No
provider is activated, no manual coordinates are supplied, no production DB
writes or live source requests occurred in this patch.

No generic parking locator is inferred: an indoor parking property needs
explicit source-specific building-role proof; outdoor parking or parcel
identity is out of scope.

Independent review hardening: the local Photon wrapper certifies a building
feature only when the returned exact house feature has a unique native OSM
identity and coordinate pair among scored replies. A different exact feature,
nested locality mismatch, POI/street/ancillary structure, mixed property,
boundary result, terminal source status or nested rental transaction cannot
certify an apartment's building point. This is a local Photon building
acceptance path, not a universal change to legacy non-Photon geocoding.

The shared map projection SQL verifies the latest matching snapshot, current
coordinates/observation time, current stock input hash, exact retained source
identity and current source/asset fields before displaying, fingerprinting or
counting a building-only point. Invalid/stale proof has a separate unverified
coverage counter; no coordinates are silently recovered/saved and no futile
automatic retry is introduced for a physically populated but invalid marker.
The existing published map remains current if coverage preflight blocks a
new generation. Direct/legacy/coincident marker click previews preserve each
individual publication's explicit precision; it is not inherited by another
publication.

The exact validated native feature is also stored as an independent receipt
inside the snapshot. Projection SQL compares its native locality, street,
house, regional, feature identity/class and point fields with the original
feature, so corruption of the raw semantic fields invalidates the marker.
Nested retained source text is inspected within a fixed node/text budget;
cadastral identifiers or explicitly mixed apartment/car/unit sales reject
the address-only proof. A newly added cadastral text claim in the current
source invalidates the projection too. Exact JSON Boolean token comparisons
reject malformed, quoted and numeric identity flags without PostgreSQL
Boolean cast exceptions. The ordinary unsupported parking-result policy is
handled separately; no parking title alone creates this building marker.

A SHA-256 of the exact locked source's retained JSON binds the complete inspected
source payload to the building receipt. Projection SQL recomputes the digest
only for explicit building markers; no raw payload is copied into metadata.
Any changed raw claim (including nested mixed property text) invalidates the
marker until source evidence is revalidated. Only the two stock top-level
`ingestion_metadata()` fields are excluded: a UTC ISO-format observed timestamp
and a canonical UUID4 run ID, after validating their exact string shape. A
malformed value invalidates the receipt; nested keys of the same name, all
native source content and other metadata remain bound. This preserves a valid
point through ordinary identical source observations. PostgreSQL hashes
canonical JSONB text, using built-in SHA-256 without extensions. SQLite hashes
canonical JSON through a deterministic local function.
