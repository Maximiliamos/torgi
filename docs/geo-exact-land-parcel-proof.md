# Exact land parcel proof (offline)
  
The existing compound-lot offline audit accepts a registry Point as OBJECT
precision even for a land asset, and previously inferred coordinate systems
per vertex. A Point may be an address label, approximate garden-settlement
marker or an otherwise unresolved point even if its number matches. It cannot
establish a parcel boundary.

The candidate reuses the exact-number/native-source-role and time-bounded
SHA-verified NSPD response gates of the existing audit. Land now additionally
requires a non-ambiguous full cadastral number, matching cadastral region,
actual Polygon/MultiPolygon, and uniform decodable coordinates in the region
sanity envelope. A declared CRS may be WGS84 lon/lat (GeoJSON convention)
or Web Mercator; projected data with no CRS is not guessed. A region envelope
guards gross errors but is not proof of precise administrative borders.
Every ring must be closed and non-self-crossing; holes are excluded from the
chosen surface point. A bounded 1,024-vertex limit fails closed for unusually
large/complex rings. An explicit historical/archive/no-boundary or geocoder
marker is not geometry evidence. Files with conflicting raw cadastral numbers
are not accepted even when one alias happens to match.

A full KN with an independently identified whole-land asset can work without
postal address. A quarter, СНТ or settlement name, house number, and area are
not an individual parcel identity. Keep those in diagnostic metadata only;
a parcel audit never chooses a publication point or marks queue success.
Do not use these approximations as a substitute for coordinates.

This changes only the already-authorized offline per-object audit/canary path,
not provider fetches, live GEO resolver, queue, map publication or DB schema.
The synthetic tests prove the reject/accept contract, not recovery of any
particular production lot. Real recovery requires the shared frozen source
snapshot and complete fresh exact receipt with native role and shape.
