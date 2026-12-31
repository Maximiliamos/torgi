# Local Photon compound house transport evidence

At 2026-12-31 worker log 19:01 UTC, three exact published lot identities failed
with address_geocoder:provider_protocol. Read-only inspection and bounded local
Photon (image ghcr.io/rtuszik/photon-docker:2.4.0) calls reproduced:

| Lot ID | Preserved house grammar | Before structured | Before free text | New two free text routes |
|---|---|---|---|---|
| 1215965 | 5-A with corpus 4 | HTTP400 | HTTP200 (8 features) | 200/200 (0/8) |
| 1488067 | 1A-2 | HTTP400 | HTTP200 (1 feature) | 200/200 (4/1) |
| 1488196 | 1Zh-28 | HTTP400 | HTTP200 (2 features) | 200/200 (0/2) |

All three structured errors were "search_phase_execution_exception all shards
failed". The formerly unhandled mixed-letter hyphens are now routed through
the existing two bounded free-text variants, using the exact same house token.
Both new routes returned 200 in all six tests, but none had the exact expected
house token. This is a protocol fix, not a proven recovered point. Numeric-only
house, normal letter suffix, slash handling and strict validation remain
unchanged. Neither provider budgets nor circuits are changed.

Five current, active, detail-verified, address-only lot controls (no cadastral
array, no source field conflict) were run through the deployed resolve_lot_geo
in a disposable diagnostic process, with outbound traffic restricted to the
local Photon, no health writes, and no DB writes. All five reproduced the
existing accepted building point exactly (13/13 HTTP200): 1562004, 1565979,
1565986, 1565990, 1566116. Apartment addresses verify a building, not a unit.

Five independent due network-wait lots with current coordinate NULL, no
cadastral array and retained verified native identity: 1034608, 1040001,
1069188, 1215135, 1233005. Local-only resolver returned no accepted point for
all five, despite 27/27 HTTP200. These are not proven index omissions versus
precision mismatches, nor newly fixed coordinate records. No retries to
open external circuits, no external requests.

Post-release canary: confirm healthy/closed local route, run controlled
read-only replay of the three malformed tokens and five known-good controls
through the exact release, confirm zero structured requests on mixed hyphens,
normal response with unchanged identity requirements and no regression. A
normal operator-authorized targeted production retry can follow only if the
existing scheduler and access gates allow it. Do not assert recovered points
without actual accepted source identity. NSPDMPS is the only currently enabled
bulk address reserve; IK12/Nominatim/Reestr54 are disabled for bulk.
