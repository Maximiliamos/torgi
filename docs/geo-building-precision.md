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
